"""Background job pipeline.

    upload -> decode audio -> VAD segmentation -> ASR -> transcript files -> NotebookLM

A single worker thread serializes ASR decoding (the recognizer is not
thread-safe and RAM is finite), so queued uploads simply wait their turn while
the UI shows each job's stage and progress. Transcript artifacts are written
under ``output/<job-id>/`` and survive server restarts; the in-memory job list
does not (documented limitation for a local tool).
"""
from __future__ import annotations

import logging
import queue
import threading
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Optional

from . import config
from .audio_io import ensure_target_rate, load_audio
from .notebooklm_client import (
    NotebookLM,
    NotebookLMBlockedError,
    NotebookLMError,
    NotebookLMAuthError,
    NotebookLMNetworkError,
    find_cli,
)
from .transcript import Meta, build_paragraphs, save_outputs

logger = logging.getLogger(__name__)

# job statuses
QUEUED, PROCESSING, DONE, ERROR = "queued", "processing", "done", "error"
# NotebookLM states
NLM_PENDING, NLM_OK, NLM_SKIPPED, NLM_FAILED = "pending", "ok", "skipped", "failed"

_STAGE_LABELS = {
    QUEUED: "Waiting in queue",
    "decoding-audio": "Reading audio file",
    "transcribing": "Transcribing speech",
    "writing-files": "Preparing transcript files",
    "syncing-notebooklm": "Sending to NotebookLM",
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
    nlm_state: str = NLM_PENDING
    nlm_message: str = ""
    notebook_id: Optional[str] = None
    source_id: Optional[str] = None
    upload_path: Optional[str] = field(default=None, repr=False)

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
            "nlm": {
                "state": self.nlm_state,
                "message": self.nlm_message,
                "notebook_id": self.notebook_id,
                "source_id": self.source_id,
            },
        }


class JobStore:
    def __init__(self, asr_service, *, output_dir: Optional[Path] = None, nlm: Optional[NotebookLM] = None):
        self.asr = asr_service
        self.output_dir = Path(output_dir) if output_dir else config.OUTPUT_DIR
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self._incoming = self.output_dir / "_incoming"
        self._incoming.mkdir(exist_ok=True)
        self.nlm = nlm if nlm is not None else NotebookLM()
        self._jobs: dict[str, Job] = {}
        self._queue: "queue.Queue[str]" = queue.Queue()
        self._lock = threading.Lock()
        self._worker: Optional[threading.Thread] = None
        self._stop = threading.Event()

    # ------------------------------------------------------------- lifecycle
    def start(self) -> None:
        self._worker = threading.Thread(target=self._worker_loop, name="asr-worker", daemon=True)
        self._worker.start()

    def stop(self, timeout: float = 5.0) -> None:
        self._stop.set()
        self._queue.put("__stop__")
        if self._worker is not None:
            self._worker.join(timeout=timeout)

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

            # 4. NotebookLM sync (never fatal for the job itself)
            self._set(job, stage="syncing-notebooklm", progress=0.93)
            self._push_notebooklm(job, files["txt"], meta.title)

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

    # ------------------------------------------------------------ NotebookLM
    def _push_notebooklm(self, job: Job, txt_path: Path, title: str, *, force: bool = False) -> None:
        """Add the transcript to NotebookLM. Never raises — records state on the job.

        ``force=True`` (manual push from the UI) ignores the auto-sync mode
        setting; the student explicitly asked for it.
        """
        from . import settings as user_settings

        mode = user_settings.effective_mode()
        if mode == "off" and not force:
            self._set(job, nlm_state=NLM_SKIPPED,
                      nlm_message="NotebookLM sync is disabled. Enable it in Settings, or use the push button.")
            return
        if find_cli() is None:
            self._set(job, nlm_state=NLM_SKIPPED, nlm_message=(
                "notebooklm CLI not found — install the NotebookLM extras "
                "(requirements-notebooklm.txt) to enable sync. "
                "Your transcript is saved and downloadable regardless."
            ))
            return
        try:
            source_id, nb_id = self.nlm.add_transcript_file(
                txt_path, title,
                notebook_id=user_settings.effective_notebook_id(),
                allow_create=(mode == "auto" or force),
            )
            self._set(job, nlm_state=NLM_OK, nlm_message="Transcript added to NotebookLM.",
                      notebook_id=nb_id, source_id=source_id)
            logger.info("job %s -> NotebookLM source %s (notebook %s)", job.id, source_id, nb_id)
        except NotebookLMAuthError:
            self._set(job, nlm_state=NLM_FAILED, nlm_message=(
                "Not connected to NotebookLM (or the session expired). "
                "Use 'Connect account' in Settings, then send again."
            ))
        except NotebookLMBlockedError:
            # Google refused the request (403 class): network path blocked or
            # flagged, or a security check. Never auto-retried.
            logger.info("job %s NotebookLM request refused (403 class)", job.id)
            self._set(job, nlm_state=NLM_FAILED, nlm_message=(
                "Google refused the NotebookLM request (HTTP 403) — your network "
                "path is blocked or flagged (VPN/proxy exit), or a Google "
                "security check triggered. Nemo-Note will not retry automatically. "
                "Try a different VPN server or system/TUN mode, wait a while, and "
                "send again. If it persists, reconnect your account in Settings "
                "(the saved session may be stale). Your transcript is saved "
                "locally either way."
            ))
        except NotebookLMNetworkError as exc:
            # Connectivity problem — do NOT tell the student their sign-in
            # expired; the saved session may be perfectly valid.
            logger.info("job %s NotebookLM sync unreachable: %s", job.id, exc)
            self._set(job, nlm_state=NLM_FAILED, nlm_message=(
                "Could not reach NotebookLM (network or proxy problem). "
                "Your session may still be valid — check the connection and send again."
            ))
        except NotebookLMError as exc:
            self._set(job, nlm_state=NLM_FAILED, nlm_message=str(exc))
        except Exception:
            logger.exception("unexpected NotebookLM failure for job %s", job.id)
            self._set(job, nlm_state=NLM_FAILED, nlm_message="Unexpected NotebookLM error (see server log).")

    def push_job_to_notebooklm(self, job: Job) -> None:
        """Manual (re-)push triggered from the UI."""
        if job.status != DONE or not job.output_dir:
            raise JobSubmitError("This job has not finished successfully yet.", status_code=409)
        txt = Path(job.output_dir) / "transcript.txt"
        if not txt.is_file():
            raise JobSubmitError("Transcript file is missing on disk.", status_code=409)
        self._set(job, nlm_state=NLM_PENDING, nlm_message="")
        self._push_notebooklm(job, txt, job.title, force=True)
        self._set(job, stage=DONE if job.status == DONE else job.stage)

    def generate_notes(self, job: Job) -> str:
        """Ask NotebookLM to turn the transcript into structured study notes."""
        from . import settings as user_settings

        if job.status != DONE:
            raise JobSubmitError("This job has not finished successfully yet.", status_code=409)
        if find_cli() is None:
            raise JobSubmitError("notebooklm CLI not found — install requirements-notebooklm.txt.", status_code=409)
        # Target the notebook this transcript actually landed in when known.
        notebook_id = job.notebook_id or user_settings.effective_notebook_id()
        return self.nlm.generate_notes(job.title, notebook_id=notebook_id)