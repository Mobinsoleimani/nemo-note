"""Nemo-Note — Persian lecture transcription -> structured local study notes.

Student-facing web UI at ``/`` (drag & drop a class recording, watch the
transcription, download the transcript, generate study notes). JSON API under
``/api/``. A legacy synchronous ``POST /recognize`` endpoint is kept for
scripts and quick tests.

Runs fully locally on CPU: sherpa-onnx + the Shenava-Koochik v1.5 int8 model.
"""
from __future__ import annotations

import logging
import shutil
import tempfile
import time
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, File, HTTPException, Query, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

from . import config
from .asr_service import ShenavaASRService
from .jobs import DONE, Job, JobStore, JobSubmitError
from .schemas import (
    AppConfigResponse,
    HealthResponse,
    JobListResponse,
    JobResponse,
    JobSummary,
    NotesEditedRequest,
    NotesRequest,
    SrResponse,
)

logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(name)s | %(message)s")
logger = logging.getLogger(__name__)

STATIC_DIR = Path(__file__).resolve().parent / "static"


@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info("Loading ASR model ...")
    asr = ShenavaASRService()
    store = JobStore(asr, output_dir=config.OUTPUT_DIR)
    store.start()
    app.state.store = store
    logger.info("Nemo-Note is ready.")
    try:
        yield
    finally:
        logger.info("Shutting down: stopping job worker ...")
        store.stop()
        app.state.store = None


app = FastAPI(
    title="Nemo-Note",
    description=(
        "Upload a class recording -> Persian transcript (Shenava-Koochik v1.5, "
        "fully local) -> structured study notes."
    ),
    version="1.1.0",
    lifespan=lifespan,
)
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.middleware("http")
async def fresh_page_assets(request: Request, call_next):
    """Keep the UI fresh after updates (local app: revalidation is cheap).

    Without this, browsers heuristically cache index.html/app.js/style.css
    from an earlier run and keep showing the OLD interface after an update
    until the user hard-refreshes. ``no-cache`` forces a revalidation
    (304 when unchanged) on every load — updates appear on a normal refresh.
    API JSON responses are untouched (they were never the problem).
    """
    response = await call_next(request)
    path = request.url.path
    if path == "/" or path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-cache"
    return response


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    """Never leak stack traces to students; log them for developers instead."""
    logger.exception("Unhandled error on %s %s: %s", request.method, request.url.path, exc)
    return JSONResponse(
        status_code=500,
        content={
            "detail": "Internal server error. Please try again; the technical details "
                      "were written to the server log."
        },
    )


# ------------------------------------------------------------------ helpers --
def _store() -> JobStore:
    store = getattr(app.state, "store", None)
    if store is None:
        raise HTTPException(status_code=503, detail="Service is starting up — try again in a few seconds.")
    return store


def _job_or_404(job_id: str) -> Job:
    job = _store().get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail=f"Job '{job_id}' not found.")
    return job


def _summary(job: Job) -> JobSummary:
    data = job.to_dict()
    return JobSummary(
        id=data["id"],
        filename=data["filename"],
        size_bytes=data["size_bytes"],
        status=data["status"],
        stage=data["stage"],
        stage_label=data["stage_label"],
        progress=data["progress"],
        error=data["error"],
        created_at=data["created_at"],
        finished_at=data["finished_at"],
        duration_sec=data["duration_sec"],
    )


# -------------------------------------------------------------------- pages --
@app.get("/", include_in_schema=False)
def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/health", response_model=HealthResponse)
def health() -> HealthResponse:
    return HealthResponse(
        status="ok",
        model_loaded=getattr(app.state, "store", None) is not None,
    )


# --------------------------------------------------------------------- API ---
@app.get("/api/config", response_model=AppConfigResponse)
def api_config() -> AppConfigResponse:
    return AppConfigResponse(
        max_upload_mb=config.MAX_UPLOAD_MB,
        supported_extensions=list(config.SUPPORTED_EXTENSIONS),
        window_seconds=config.WINDOW_SECONDS,
        threads=config.NUM_THREADS,
    )


@app.post("/api/jobs", response_model=JobResponse, status_code=202)
async def create_job(file: UploadFile = File(...)) -> JobResponse:
    """Upload a class recording (audio or video) and queue transcription."""
    if not file.filename:
        raise HTTPException(status_code=400, detail="No filename provided.")
    try:
        job = await run_in_threadpool(_store().submit, file.filename, file.file)
    except JobSubmitError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc))
    return job.to_dict()


@app.get("/api/jobs", response_model=JobListResponse)
def list_jobs(limit: int = Query(50, ge=1, le=200)) -> JobListResponse:
    return JobListResponse(jobs=[_summary(j) for j in _store().list(limit)])


@app.get("/api/jobs/{job_id}", response_model=JobResponse)
def get_job(job_id: str) -> JobResponse:
    return _job_or_404(job_id).to_dict()


@app.get("/api/jobs/{job_id}/download")
def download_transcript(job_id: str, format: str = Query("txt")) -> FileResponse:
    job = _job_or_404(job_id)
    if job.status != DONE or not job.output_dir:
        raise HTTPException(status_code=409, detail="Transcript is not ready yet.")
    fmt = format.lower()
    if fmt not in ("txt", "md", "srt", "json"):
        raise HTTPException(status_code=400, detail="format must be one of: txt, md, srt, json")
    path = Path(job.output_dir) / f"transcript.{fmt}"
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Transcript file is missing on disk.")
    media_types = {
        "txt": "text/plain",
        "md": "text/markdown",
        "srt": "application/x-subrip",
        "json": "application/json",
    }
    stem = Path(job.filename).stem or "transcript"
    return FileResponse(
        path,
        media_type=f"{media_types[fmt]}; charset=utf-8",
        filename=f"{stem}_transcript.{fmt}",
    )


# ------------------------------------------------- structured study notes ----
# Local feature: cleaning -> segmentation -> grounded notes, exports as
# Markdown / JSON / print-ready HTML. Optional LLM enhancement only when the
# user configures a provider. Fully local — no external services, no ASR re-run.
@app.post("/api/jobs/{job_id}/study-notes", status_code=202)
async def request_study_notes(job_id: str, req: NotesRequest) -> dict:
    """Queue structured study-notes generation for a finished job."""
    job = _job_or_404(job_id)
    try:
        job = await run_in_threadpool(_store().request_notes, job.id, basic=req.basic)
    except JobSubmitError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc))
    return {"ok": True, "job": job.to_dict()}


@app.get("/api/jobs/{job_id}/study-notes")
async def study_notes_status(job_id: str) -> dict:
    """Status of the (optional) study-notes generation for a job."""
    from . import notes_llm

    job = _job_or_404(job_id)
    n_dir = Path(job.output_dir) / "notes" if job.output_dir else None
    return {
        "ok": True,
        "job_id": job.id,
        "notes_status": job.notes_status,
        "notes_error": job.notes_error,
        "notes_mode": job.notes_mode,
        "has_notes": bool(n_dir and (n_dir / "notes.json").is_file()),
        "has_edited": bool(n_dir and (n_dir / "notes_edited.json").is_file()),
        "llm_configured": notes_llm.settings_from_config().configured,
    }


@app.get("/api/jobs/{job_id}/study-notes/download")
async def download_study_notes(job_id: str, format: str = Query("md")) -> Response:
    """Download generated (or edited) notes: format=md|json|html.

    md/json download as attachments; html is served inline so the
    print-ready view opens directly in a browser tab (Ctrl+P → Save as
    PDF) — the zero-dependency PDF path.
    """
    job = _job_or_404(job_id)
    fmt = (format or "md").lower()
    if fmt not in ("md", "json", "html"):
        raise HTTPException(status_code=400, detail="format must be md, json, or html")
    try:
        path, inline, media, filename = await run_in_threadpool(_store().notes_download, job, fmt)
    except JobSubmitError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc))
    if fmt == "html":
        # Inline: the print view should open in the tab, not download.
        if path is not None:
            return FileResponse(path, media_type=media)
        return Response(content=inline or "", media_type=media)
    if path is not None:
        return FileResponse(path, media_type=media, filename=filename)
    return Response(
        content=inline or "", media_type=media,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@app.put("/api/jobs/{job_id}/study-notes/edited")
async def save_edited_study_notes(job_id: str, req: NotesEditedRequest) -> dict:
    """Validate and persist user-edited notes (raw transcript is never touched)."""
    job = _job_or_404(job_id)
    try:
        await run_in_threadpool(_store().save_edited_notes, job, req.notes)
    except JobSubmitError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"ok": True}


# ------------------------------------------------------------- legacy API ---
@app.post("/recognize", response_model=SrResponse, deprecated=True)
async def recognize(data: UploadFile = File(...)) -> SrResponse:
    """Synchronous transcription for short clips. Prefer POST /api/jobs for lectures."""
    store = _store()
    suffix = Path(data.filename or "").suffix.lower()
    if not data.filename or suffix not in config.SUPPORTED_EXTENSIONS:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported format. Supported: {', '.join(config.SUPPORTED_EXTENSIONS)}",
        )

    tmp = tempfile.NamedTemporaryFile(suffix=suffix, delete=False)
    tmp_path = Path(tmp.name)
    try:
        shutil.copyfileobj(data.file, tmp)
        tmp.close()
        t0 = time.perf_counter()
        try:
            result = await run_in_threadpool(store.asr.transcribe_file, tmp_path)
        except Exception as exc:
            logger.exception("Transcription failed")
            raise HTTPException(status_code=500, detail=f"Transcription failed: {exc}")
        latency_ms = (time.perf_counter() - t0) * 1000
        rtf = result.process_sec / result.duration_sec if result.duration_sec > 0 else 0.0
        return SrResponse(
            text=result.text,
            confidence=0.0,
            latency_ms=round(latency_ms, 2),
            duration_sec=round(result.duration_sec, 2),
            rtf=round(rtf, 4),
        )
    finally:
        tmp_path.unlink(missing_ok=True)


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("app.main:app", host=config.HOST, port=config.PORT, workers=1)