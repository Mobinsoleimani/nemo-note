"""Background job pipeline.

    upload -> decode audio -> VAD segmentation -> ASR -> transcript files

A single worker thread serializes ASR decoding (the recognizer is not
thread-safe and RAM is finite), so queued uploads simply wait their turn while
the UI shows each job's stage and progress. Transcript artifacts are written
under ``output/<job-id>/`` and survive server restarts; the in-memory job list
does not (documented limitation for a local tool).
"""
from __future__ import annotations

import json
import logging
import queue
import threading
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Optional

from . import config
from .audio_io import ensure_target_rate, load_audio
from .transcript import Meta, build_paragraphs, save_outputs

logger = logging.getLogger(__name__)

# job statuses
QUEUED, PROCESSING, DONE, ERROR = "queued", "processing", "done", "error"
# Study-notes states (local feature)
NOTES_NONE, NOTES_QUEUED, NOTES_RUNNING, NOTES_DONE, NOTES_ERROR = (
    "none", "queued", "running", "done", "error",
)

_STAGE_LABELS = {
    QUEUED: "Waiting in queue",
    "decoding-audio": "Reading audio file",
    "transcribing": "Transcribing speech",
    "writing-files": "Preparing transcript files",
    DONE: "Done",
    ERROR: "Error",
}


class JobSubmitError(ValueError):
    """Raised when an upload is rejected before a job is created."""

    def __init__(self, message: str, status_code: int = 400):
        super().__init__(message)
        self.status_code = status_code


def _friendly_error(exc: Exception) -> str:
    """Turn exceptions into short, student-friendly messages."""
    from .audio_io import AudioError

    if isinstance(exc, AudioError):
        return str(exc)
    if isinstance(exc, ValueError):
        return str(exc)
    logger.debug("raw error for user message", exc_info=exc)
    return f"Unexpected error: {type(exc).__name__}: {exc}"


def notes_dir(job: "Job") -> Path:
    """Directory holding a job's generated study notes (created on demand)."""
    return Path(job.output_dir) / "notes" if job.output_dir else Path() / "notes"


@dataclass
class Job:
    id: str
    filename: str
    size_bytes: int
    created_at: float = field(default_factory=time.time)
    status: str = QUEUED
    stage: str = QUEUED
    stage_detail: str = ""
    progress: float = 0.0
    error: Optional[str] = None
    finished_at: Optional[float] = None
    duration_sec: Optional[float] = None
    process_sec: Optional[float] = None
    rtf: Optional[float] = None
    window_count: Optional[int] = None
    output_dir: Optional[str] = None
    files: dict = field(default_factory=dict)  # format -> download URL
    preview: str = ""
    upload_path: Optional[str] = field(default=None, repr=False)
    # Structured study notes (local)
    notes_status: str = NOTES_NONE
    notes_error: str = ""
    notes_mode: str = ""  # "basic" | "llm-enhanced" once generated

    @property
    def title(self) -> str:
        stem = Path(self.filename).stem.strip() or "lecture"
        return f"{stem} — {datetime.fromtimestamp(self.created_at).strftime('%Y-%m-%d %H:%M')}"

    def stage_label(self) -> str:
        return _STAGE_LABELS.get(self.stage, self.stage)

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "filename": self.filename,
            "size_bytes": self.size_bytes,
            "status": self.status,
            "stage": self.stage,
            "stage_label": self.stage_label(),
            "stage_detail": self.stage_detail,
            "progress": round(self.progress, 3),
            "error": self.error,
            "created_at": self.created_at,
            "finished_at": self.finished_at,
            "duration_sec": self.duration_sec,
            "process_sec": self.process_sec,
            "rtf": self.rtf,
            "window_count": self.window_count,
            "files": dict(self.files),
            "preview": self.preview,
            "notes_status": self.notes_status,
            "notes_error": self.notes_error,
            "notes_mode": self.notes_mode,
            "has_notes": notes_dir(self).joinpath("notes.json").is_file() if self.output_dir else False,
            "has_edited_notes": (notes_dir(self) / "notes_edited.json").is_file()
            if self.output_dir else False,
        }


class JobStore:
    def __init__(self, asr_service, *, output_dir: Optional[Path] = None):
        self.asr = asr_service
        self.output_dir = Path(output_dir) if output_dir else config.OUTPUT_DIR
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self._incoming = self.output_dir / "_incoming"
        self._incoming.mkdir(exist_ok=True)
        self._jobs: dict[str, Job] = {}
        self._queue: "queue.Queue[str]" = queue.Queue()
        self._lock = threading.Lock()
        self._worker: Optional[threading.Thread] = None
        self._stop = threading.Event()
        # Study-notes worker: a second, single-threaded queue so note
        # generation never blocks (or re-runs) ASR, and repeated requests
        # can never produce conflicting outputs.
        self._notes_queue: "queue.Queue[str]" = queue.Queue()
        self._notes_worker: Optional[threading.Thread] = None
        self._notes_stop = threading.Event()

    # ------------------------------------------------------------- lifecycle
    def start(self) -> None:
        self._worker = threading.Thread(target=self._worker_loop, name="asr-worker", daemon=True)
        self._worker.start()
        self._notes_worker = threading.Thread(
            target=self._notes_worker_loop, name="notes-worker", daemon=True
        )
        self._notes_worker.start()

    def stop(self, timeout: float = 5.0) -> None:
        self._stop.set()
        self._queue.put("__stop__")
        if self._worker is not None:
            self._worker.join(timeout=timeout)
        self._notes_stop.set()
        self._notes_queue.put("__stop__")
        if self._notes_worker is not None:
            self._notes_worker.join(timeout=timeout)

    # ---------------------------------------------------------------- submit
    def submit(self, filename: str, fileobj) -> Job:
        """Spool an uploaded file to disk and queue a transcription job."""
        ext = Path(filename or "").suffix.lower()
        if ext not in config.SUPPORTED_EXTENSIONS:
            raise JobSubmitError(
                f"Unsupported file type '{ext or filename or '?'}'. "
                f"Supported: {', '.join(config.SUPPORTED_EXTENSIONS)}"
            )

        job_id = datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:6]
        dest = self._incoming / f"{job_id}{ext}"
        limit = config.MAX_UPLOAD_MB * 1024 * 1024
        size = 0
        try:
            with open(dest, "wb") as out:
                while True:
                    chunk = fileobj.read(1024 * 1024)
                    if not chunk:
                        break
                    size += len(chunk)
                    if size > limit:
                        raise JobSubmitError(
                            f"File is larger than {config.MAX_UPLOAD_MB} MB "
                            "(configurable via MAX_UPLOAD_MB).",
                            status_code=413,
                        )
                    out.write(chunk)
        except JobSubmitError:
            dest.unlink(missing_ok=True)
            raise
        except Exception as exc:
            dest.unlink(missing_ok=True)
            raise JobSubmitError(f"Could not read the upload: {exc}") from exc

        if size == 0:
            dest.unlink(missing_ok=True)
            raise JobSubmitError("The uploaded file is empty.", status_code=400)

        job = Job(id=job_id, filename=Path(filename).name, size_bytes=size, upload_path=str(dest))
        with self._lock:
            self._jobs[job_id] = job
        self._queue.put(job_id)
        logger.info("job %s queued: %s (%.1f MB)", job_id, job.filename, size / 1e6)
        return job

    # ----------------------------------------------------------------- query
    def get(self, job_id: str) -> Optional[Job]:
        with self._lock:
            return self._jobs.get(job_id)

    def list(self, limit: int = 50) -> list[Job]:
        with self._lock:
            jobs = list(self._jobs.values())
        jobs.sort(key=lambda j: j.created_at, reverse=True)
        return jobs[:limit]

    # ---------------------------------------------------------------- worker
    def _worker_loop(self) -> None:
        while not self._stop.is_set():
            try:
                job_id = self._queue.get(timeout=0.5)
            except queue.Empty:
                continue
            if job_id == "__stop__":
                break
            job = self.get(job_id)
            if job is not None and job.status == QUEUED:
                self._run(job)

    @staticmethod
    def _set(job: Job, **kw) -> None:
        for key, value in kw.items():
            setattr(job, key, value)

    def _run(self, job: Job) -> None:
        t_start = time.perf_counter()
        self._set(job, status=PROCESSING, stage="decoding-audio", progress=0.03)
        try:
            # 1. decode + resample to 16 kHz mono
            wav, sr = load_audio(job.upload_path)
            wav, sr = ensure_target_rate(wav, sr)
            duration = len(wav) / sr
            if duration < 0.5:
                raise ValueError("The audio is shorter than 0.5 s — nothing to transcribe.")
            self._set(job, duration_sec=round(duration, 2), stage="transcribing", progress=0.08)

            # 2. ASR (segmentation + windowed decoding), with progress reporting
            def cb(frac: float, detail: str) -> None:
                counter = detail.split(" ", 1)[1] if detail.startswith("transcribing ") else ""
                self._set(
                    job,
                    progress=0.08 + 0.77 * min(1.0, max(0.0, frac)),
                    stage_detail=counter,
                )

            result = self.asr.transcribe(wav, sr, progress=cb)
            self._set(job, progress=0.87, stage="writing-files")

            # 3. structured transcript artifacts
            paragraphs = build_paragraphs(result.segments)
            meta = Meta(
                title=Path(job.filename).stem.strip() or "lecture",
                source_name=job.filename,
                duration_sec=duration,
                extra={
                    "window_count": result.window_count,
                    "segment_count": len(result.segments),
                },
            )
            stats = {
                "rtf": round(result.process_sec / duration, 4) if duration else 0.0,
                "windows": result.window_count,
                "segments": len(result.segments),
            }
            job_dir = self.output_dir / job.id
            files = save_outputs(job_dir, paragraphs, result.segments, meta, stats)
            job.output_dir = str(job_dir)
            job.files = {fmt: f"/api/jobs/{job.id}/download?format={fmt}" for fmt in files}
            job.preview = result.text[:600]
            job.process_sec = round(result.process_sec, 2)
            job.rtf = stats["rtf"]
            job.window_count = result.window_count

            self._set(job, status=DONE, stage=DONE, progress=1.0, finished_at=time.time())
            logger.info(
                "job %s done: %.0fs audio in %.1fs (RTF %.3f, %d windows)",
                job.id, duration, time.perf_counter() - t_start, job.rtf or 0.0, job.window_count or 0,
            )
        except Exception as exc:
            logger.exception("job %s failed", job.id)
            self._set(
                job, status=ERROR, stage=ERROR,
                error=_friendly_error(exc), finished_at=time.time(),
            )
        finally:
            if job.upload_path:
                try:
                    Path(job.upload_path).unlink(missing_ok=True)
                except OSError:
                    pass

    # -------------------------------------------------------- study notes ---
    # Local, optional, deterministic: no external services and no ASR re-run.
    # Generation happens on a dedicated single worker thread, so
    # long lectures never block request handling or the transcription queue,
    # and repeated requests can never produce conflicting outputs.

    def request_notes(self, job_id: str, *, basic: bool = False) -> Job:
        """Queue structured study-notes generation for a finished job."""
        job = self.get(job_id)
        if job is None:
            raise JobSubmitError(f"Job '{job_id}' not found.", status_code=404)
        if job.status != DONE or not job.output_dir:
            raise JobSubmitError("This job has not finished successfully yet.", status_code=409)
        with self._lock:
            if job.notes_status in (NOTES_QUEUED, NOTES_RUNNING):
                raise JobSubmitError(
                    "Study notes are already being generated for this job.", status_code=409
                )
            self._set(job, notes_status=NOTES_QUEUED, notes_error="")
        self._notes_queue.put((job_id, bool(basic)))
        logger.info("study notes queued for job %s (basic=%s)", job_id, basic)
        return job

    def _notes_worker_loop(self) -> None:
        while not self._notes_stop.is_set():
            try:
                item = self._notes_queue.get(timeout=0.5)
            except queue.Empty:
                continue
            if item == "__stop__":
                break
            job_id, basic = item
            job = self.get(job_id)
            if job is None or job.status != DONE:
                continue
            self._process_notes(job, basic=basic)

    def _process_notes(self, job: Job, *, basic: bool) -> None:
        """Generate and save structured notes. Never raises — records state."""
        self._set(job, notes_status=NOTES_RUNNING, notes_error="")
        try:
            from . import study_notes as sn

            transcript_json = Path(job.output_dir) / "transcript.json"
            if not transcript_json.is_file():
                raise ValueError(
                    "transcript files are missing for this job (transcript.json not found)."
                )
            data = json.loads(transcript_json.read_text(encoding="utf-8"))
            segments = [
                SimpleNamespace(
                    start=float(s.get("start", 0.0)),
                    end=float(s.get("end", 0.0)),
                    text=str(s.get("text", "")),
                )
                for s in (data.get("segments") or [])
            ]
            meta = data.get("meta") or {}
            lecture = {
                "title": meta.get("title") or job.title,
                "course": "",
                "session_number": None,
                "duration_seconds": meta.get("duration_sec", job.duration_sec),
                "transcript_id": job.id,
                "source_name": meta.get("source_name") or job.filename,
                "created_at": str(meta.get("created_at")
                                  or datetime.fromtimestamp(job.created_at).isoformat(timespec="seconds")),
                "asr_model": f"{Path(config.MODEL_DIR).name} (sherpa-onnx)",
            }

            llm_enrich = None
            if not basic:
                from . import notes_llm

                if notes_llm.settings_from_config().configured:
                    llm_enrich = lambda notes, lang: notes_llm.enrich(notes, lang)

            notes = sn.generate_notes(
                segments, lecture=lecture,
                language=(config.NOTES_LANG or "").strip().lower(),
                llm_enrich=llm_enrich,
            )
            problems = sn.validate_notes(notes)
            if problems:
                raise ValueError("notes failed validation: " + "; ".join(problems))

            n_dir = notes_dir(job)
            n_dir.mkdir(parents=True, exist_ok=True)
            # Regeneration replaces the generated artifacts; a stale edited
            # copy would silently shadow them, so it goes with the old run.
            (n_dir / "notes_edited.json").unlink(missing_ok=True)

            cleaned = sn.clean_transcript(segments)
            lines: list[str] = []
            for s in cleaned.sentences:
                if s.para_start and lines:
                    lines.append("")
                lines.append(s.text)
            sn.atomic_write_text(n_dir / "cleaned_transcript.txt", "\n".join(lines) + "\n")
            sn.atomic_write_text(
                n_dir / "notes.json", json.dumps(notes, ensure_ascii=False, indent=2)
            )
            sn.atomic_write_text(n_dir / "notes.md", sn.render_markdown(notes))
            sn.atomic_write_text(n_dir / "notes.html", sn.render_html(notes))

            mode = (notes.get("generator") or {}).get("mode", "basic")
            self._set(job, notes_status=NOTES_DONE, notes_mode=mode, notes_error="")
            logger.info(
                "study notes ready for job %s (%s, %d topics)",
                job.id, mode, len(notes.get("topics") or []),
            )
        except Exception as exc:
            logger.exception("study notes failed for job %s", job.id)
            self._set(job, notes_status=NOTES_ERROR, notes_error=_friendly_error(exc))

    def save_edited_notes(self, job: Job, data: dict) -> dict:
        """Validate and persist a user-edited notes object (atomic write).

        The raw transcript is never touched; the edited version is stored
        beside the generated notes and takes precedence for all exports.
        """
        from . import study_notes as sn

        if job.status != DONE or not job.output_dir:
            raise JobSubmitError("This job has no finished transcript to annotate.", status_code=409)
        if not isinstance(data, dict):
            raise ValueError("edited notes must be a JSON object")
        problems = sn.validate_notes(data)
        if problems:
            raise ValueError("; ".join(problems))
        normalized = sn.normalize_notes(data)
        n_dir = notes_dir(job)
        n_dir.mkdir(parents=True, exist_ok=True)
        sn.atomic_write_text(
            n_dir / "notes_edited.json",
            json.dumps(normalized, ensure_ascii=False, indent=2),
        )
        return normalized

    def notes_download(self, job: Job, fmt: str):
        """Resolve a notes download: ``(file_path | None, inline_text | None,
        media_type, filename)``. The edited version wins when present."""
        from . import study_notes as sn

        n_dir = notes_dir(job)
        generated = {
            "json": n_dir / "notes.json",
            "md": n_dir / "notes.md",
            "html": n_dir / "notes.html",
        }.get(fmt)
        if generated is None or not generated.is_file():
            raise JobSubmitError(
                "No study notes generated yet — press 'Generate study notes' first.",
                status_code=409,
            )
        stem = (Path(job.filename).stem or "lecture").strip() or "lecture"
        base = f"{stem}_notes"
        media = {"json": "application/json", "md": "text/markdown; charset=utf-8",
                 "html": "text/html; charset=utf-8"}[fmt]
        edited = n_dir / "notes_edited.json"
        if fmt == "json":
            if edited.is_file():
                return edited, None, media, f"{base}.json"
            return generated, None, media, f"{base}.json"
        # md / html: always render on the fly from the JSON source — the
        # edited version wins when present, and the renderer's current
        # styling applies even to notes generated before a styling update.
        src = edited if edited.is_file() else n_dir / "notes.json"
        if not src.is_file():
            raise JobSubmitError(
                "No study notes generated yet — press 'Generate study notes' first.",
                status_code=409,
            )
        data = json.loads(src.read_text(encoding="utf-8"))
        rendered = sn.render_markdown(data) if fmt == "md" else sn.render_html(data)
        name = f"{base}.md" if fmt == "md" else f"{base}_print.html"
        return None, rendered, media, name