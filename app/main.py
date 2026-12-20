"""Nemo-Note — Persian lecture transcription -> structured notes -> NotebookLM.

Student-facing web UI at ``/`` (drag & drop a class recording, watch the
transcription, download the transcript, push it to NotebookLM). JSON API under
``/api/``. A legacy synchronous ``POST /recognize`` endpoint is kept for
scripts and quick tests.

Runs fully locally on CPU: sherpa-onnx + the Shenava-Koochik v1.5 int8 model.
"""
from __future__ import annotations

import logging
import re
import shutil
import tempfile
import time
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, File, HTTPException, Query, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from . import config
from . import settings as user_settings
from .asr_service import ShenavaASRService
from .jobs import DONE, Job, JobStore, JobSubmitError
from .notebooklm_auth import LOGIN
from .notebooklm_client import NotebookLM, NotebookLMError, NotebookLMAuthError, find_cli
from .schemas import (
    AppConfigResponse,
    HealthResponse,
    JobListResponse,
    JobResponse,
    JobSummary,
    LoginRequest,
    NotesResponse,
    NlmSettingsRequest,
    NlmStatusResponse,
    NotebookCreateRequest,
    SrResponse,
    UseNotebookRequest,
)

# Simple, permissive Gmail-format check. The address is validated but never
# stored or transmitted — Google sign-in happens in the browser.
EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}$")

logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(name)s | %(message)s")
logger = logging.getLogger(__name__)

STATIC_DIR = Path(__file__).resolve().parent / "static"


@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info("Loading ASR model ...")
    asr = ShenavaASRService()
    store = JobStore(asr, output_dir=config.OUTPUT_DIR, nlm=NotebookLM())
    store.start()
    app.state.store = store
    logger.info("Nemo-Note is ready.")
    try:
        yield
    finally:
        logger.info("Shutting down: stopping login process (if any) ...")
        # Kill an in-flight sign-in (CLI + its browser) so nothing is orphaned
        # and can hold the sign-in profile locked after the restart.
        LOGIN.cancel()
        logger.info("Shutting down: stopping job worker ...")
        store.stop()
        app.state.store = None


app = FastAPI(
    title="Nemo-Note",
    description=(
        "Upload a class recording -> Persian transcript (Shenava-Koochik v1.5, "
        "fully local) -> structured notes in NotebookLM."
    ),
    version="1.0.0",
    lifespan=lifespan,
)
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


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
        notebooklm_mode=config.NOTEBOOKLM_MODE,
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


@app.post("/api/jobs/{job_id}/notebooklm", response_model=JobResponse)
async def repush_to_notebooklm(job_id: str) -> JobResponse:
    """(Re-)push the finished transcript to NotebookLM."""
    job = _job_or_404(job_id)
    try:
        await run_in_threadpool(_store().push_job_to_notebooklm, job)
    except JobSubmitError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc))
    return job.to_dict()


@app.post("/api/jobs/{job_id}/notes", response_model=NotesResponse)
async def generate_notes(job_id: str) -> NotesResponse:
    """Ask NotebookLM to turn the transcript into structured study notes."""
    job = _job_or_404(job_id)
    try:
        note = await run_in_threadpool(_store().generate_notes, job)
    except JobSubmitError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc))
    except NotebookLMError as exc:
        raise HTTPException(status_code=502, detail=str(exc))
    return NotesResponse(
        ok=True,
        message="Notes generated and saved in NotebookLM.",
        note=(note or "")[:2000],
    )


@app.post("/api/notebooklm/check", response_model=NlmStatusResponse)
async def notebooklm_check() -> NlmStatusResponse:
    info = await run_in_threadpool(NotebookLM().auth_info)
    return NlmStatusResponse(
        cli_found=info["cli_found"],
        authenticated=info["authenticated"],
        mode=user_settings.effective_mode(),
        detail=info.get("detail", ""),
    )


@app.get("/api/notebooklm/status")
async def notebooklm_status() -> dict:
    """Rich connection status for the Settings panel and the UI badge."""

    def _collect() -> dict:
        cli_found = find_cli() is not None
        authenticated = False
        account = None
        detail = ""
        if cli_found:
            try:
                res = NotebookLM().auth_check(test=False)
                authenticated = bool(res.get("ok"))
                account = res.get("account")
                detail = res.get("detail", "")
            except NotebookLMError as exc:
                detail = str(exc)
        else:
            detail = "notebooklm CLI not found (install requirements-notebooklm.txt)"
        stored = user_settings.load()
        return {
            "cli_found": cli_found,
            "authenticated": authenticated,
            "account": account,
            "detail": detail,
            "mode": user_settings.effective_mode(),
            "notebook_id": stored.get("notebook_id"),
            "notebook_title": stored.get("notebook_title"),
            "login": LOGIN.status(),
        }

    return await run_in_threadpool(_collect)


@app.get("/api/notebooklm/notebooks")
async def notebooklm_list_notebooks() -> dict:
    def _do() -> dict:
        try:
            return {"ok": True, "notebooks": NotebookLM().list_notebooks()}
        except NotebookLMAuthError:
            return {"ok": False, "error": "not_authenticated", "notebooks": []}
        except NotebookLMError as exc:
            return {"ok": False, "error": str(exc), "notebooks": []}

    return await run_in_threadpool(_do)


@app.post("/api/notebooklm/notebooks")
async def notebooklm_create_notebook(req: NotebookCreateRequest) -> dict:
    title = (req.title or "").strip()
    if not title:
        raise HTTPException(status_code=400, detail="Notebook title is required.")

    def _do() -> dict:
        nlm = NotebookLM()
        nb_id = nlm.create_notebook(title, set_active=False)
        try:
            nlm.set_notebook(nb_id)  # make it the CLI's current notebook too
        except NotebookLMError:
            pass  # non-fatal: we pass -n explicitly anyway
        user_settings.save(notebook_id=nb_id, notebook_title=title)
        return {"ok": True, "notebook_id": nb_id, "title": title}

    try:
        return await run_in_threadpool(_do)
    except NotebookLMAuthError:
        raise HTTPException(status_code=401, detail="Not connected to NotebookLM.")
    except NotebookLMError as exc:
        raise HTTPException(status_code=502, detail=str(exc))


@app.post("/api/notebooklm/use")
async def notebooklm_use(req: UseNotebookRequest) -> dict:
    nb_id = (req.notebook_id or "").strip()
    if not nb_id:
        raise HTTPException(status_code=400, detail="notebook_id is required.")

    def _do() -> dict:
        nlm = NotebookLM()
        nlm.set_notebook(nb_id)
        title = None
        try:  # best-effort: resolve a human-readable title
            for nb in nlm.list_notebooks():
                if nb["id"] == nb_id:
                    title = nb["title"]
                    break
        except NotebookLMError:
            pass
        user_settings.save(notebook_id=nb_id, notebook_title=title)
        return {"ok": True, "notebook_id": nb_id, "title": title}

    try:
        return await run_in_threadpool(_do)
    except NotebookLMAuthError:
        raise HTTPException(status_code=401, detail="Not connected to NotebookLM.")
    except NotebookLMError as exc:
        raise HTTPException(status_code=502, detail=str(exc))


@app.post("/api/notebooklm/settings")
async def notebooklm_save_settings(req: NlmSettingsRequest) -> dict:
    updates: dict = {}
    if req.mode is not None:
        if req.mode not in ("auto", "source", "off"):
            raise HTTPException(status_code=400, detail="mode must be one of: auto, source, off")
        updates["notebooklm_mode"] = req.mode
    if req.notebook_id is not None:
        updates["notebook_id"] = req.notebook_id.strip() or None
    try:
        saved = user_settings.save(**updates)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"ok": True, "settings": saved, "mode": user_settings.effective_mode()}


@app.post("/api/notebooklm/login")
async def notebooklm_login(req: LoginRequest) -> dict:
    """Start the guided Google sign-in via the official CLI browser flow.

    The email address is format-validated only: it is never stored, logged, or
    sent anywhere. The CLI does not accept an email parameter — the student
    selects their Google account in the browser window that opens.
    """
    email = (req.email or "").strip()
    if email and not EMAIL_RE.match(email):
        raise HTTPException(status_code=400, detail="That does not look like a valid email address.")
    started, message = await run_in_threadpool(LOGIN.start)
    if not started:
        raise HTTPException(status_code=409, detail=message)
    return {
        "ok": True,
        "note": "Complete the sign-in in the browser window that opened; choose your Google account there.",
        "login": LOGIN.status(),
    }


@app.get("/api/notebooklm/login/status")
async def notebooklm_login_status() -> dict:
    return {"ok": True, "login": LOGIN.status()}


@app.post("/api/notebooklm/login/cancel")
async def notebooklm_login_cancel() -> dict:
    cancelled = LOGIN.cancel()
    return {"ok": True, "cancelled": cancelled, "login": LOGIN.status()}


@app.post("/api/notebooklm/disconnect")
async def notebooklm_disconnect() -> dict:
    """Clear the saved NotebookLM session (Google account itself is untouched)."""

    def _do() -> dict:
        detail = ""
        if find_cli() is not None:
            try:
                detail = NotebookLM().disconnect()
            except NotebookLMError as exc:
                detail = str(exc)
        user_settings.save(notebook_id=None, notebook_title=None)
        return {"ok": True, "detail": detail}

    return await run_in_threadpool(_do)


@app.post("/api/notebooklm/test")
async def notebooklm_test() -> dict:
    """Verify the saved session against NotebookLM (requires network)."""

    def _do() -> dict:
        if find_cli() is None:
            return {"ok": False, "detail": "notebooklm CLI not found."}
        try:
            res = NotebookLM().auth_check(test=True)
        except NotebookLMError as exc:
            return {"ok": False, "detail": str(exc)}
        ok = bool(res.get("ok"))
        return {
            "ok": ok,
            "account": res.get("account"),
            "detail": res.get("detail") or ("Connection verified." if ok else "Check failed."),
        }

    return await run_in_threadpool(_do)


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