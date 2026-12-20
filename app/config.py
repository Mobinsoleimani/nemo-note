"""Central configuration for Nemo-Note.

Every value can be overridden with an environment variable (see ``.env.example``).
Defaults are chosen so the app runs comfortably on an ordinary student laptop
(CPU-only) while handling 45-60 minute lectures.
"""
from __future__ import annotations

import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent


def _load_dotenv(path: Path | None = None) -> None:
    """Minimal .env loader (no dependency). Real environment variables win."""
    env_path = path or (BASE_DIR / ".env")
    if not env_path.is_file():
        return
    try:
        for line in env_path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            key = key.strip()
            value = value.split(" #", 1)[0].strip().strip("'\"")
            if key and key not in os.environ:
                os.environ[key] = value
    except OSError:
        pass


_load_dotenv()


def _env(name: str, default: str) -> str:
    return os.environ.get(name, default).strip()


def _env_int(name: str, default: int) -> int:
    try:
        return int(_env(name, str(default)))
    except ValueError:
        return default


def _env_float(name: str, default: float) -> float:
    try:
        return float(_env(name, str(default)))
    except ValueError:
        return default


# ------------------------------------------------------------------ model ---
MODEL_DIR = Path(
    _env("SHENAVA_MODEL_DIR", str(BASE_DIR / "nemo-dependency" / "shenava-koochik-v1.5"))
)


def _model_file(stem: str) -> str:
    """Prefer the int8 export (~3.5x smaller, byte-identical output); fall back to fp32."""
    for name in (f"{stem}.int8.onnx", f"{stem}.onnx"):
        path = MODEL_DIR / name
        if path.is_file():
            return str(path)
    return str(MODEL_DIR / f"{stem}.int8.onnx")  # let sherpa-onnx raise the real error


ENCODER_PATH = _model_file("encoder")
DECODER_PATH = _model_file("decoder")
JOINER_PATH = _model_file("joiner")
TOKENS_PATH = str(MODEL_DIR / "tokens.txt")

SAMPLE_RATE = 16_000
FEATURE_DIM = 80
MODEL_TYPE = "nemo_transducer"  # required by this NeMo-exported model
DECODING_METHOD = _env("ASR_DECODING_METHOD", "greedy_search")


def _default_threads() -> int:
    # Benchmarks show 4 threads is optimal on typical laptops (hyperthreading hurts).
    return max(1, min(4, os.cpu_count() or 2))


NUM_THREADS = _env_int("ASR_NUM_THREADS", _default_threads())

# --------------------------------------------------- segmentation / windows --
# Long files are cut into decode windows at silence boundaries. 45 s windows keep
# the full-context FastConformer accurate while staying light on memory.
WINDOW_SECONDS = _env_float("ASR_WINDOW_SECONDS", 45.0)

# Energy-based voice activity detection (no extra model downloads needed).
VAD_MARGIN_DB = _env_float("VAD_MARGIN_DB", 8.0)          # speech must exceed the noise floor by this much
VAD_HYSTERESIS_DB = _env_float("VAD_HYSTERESIS_DB", 2.0)  # dual-threshold band around the estimate
VAD_MIN_SPEECH_S = _env_float("VAD_MIN_SPEECH_S", 0.25)   # drop blips shorter than this
VAD_MIN_SILENCE_S = _env_float("VAD_MIN_SILENCE_S", 0.5)  # hangover: pauses shorter than this stay inside a segment
VAD_PAD_S = _env_float("VAD_PAD_S", 0.15)                 # padding added around each detected segment
VAD_MIN_SPEECH_RATIO = _env_float("VAD_MIN_SPEECH_RATIO", 0.02)  # if <2% of the file is "speech", decode the whole file

# Transcript formatting.
PARAGRAPH_GAP_S = _env_float("PARAGRAPH_GAP_S", 1.5)      # pause longer than this -> new paragraph
PARAGRAPH_MAX_CHARS = _env_int("PARAGRAPH_MAX_CHARS", 1400)
SRT_MAX_CUE_S = _env_float("SRT_MAX_CUE_S", 12.0)

# ----------------------------------------------------------------- server ---
HOST = _env("RUN_HOST", "127.0.0.1")
PORT = _env_int("RUN_PORT", 8000)
MAX_UPLOAD_MB = _env_int("MAX_UPLOAD_MB", 500)
OUTPUT_DIR = Path(_env("OUTPUT_DIR", str(BASE_DIR / "output")))
OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

SUPPORTED_EXTENSIONS = (
    ".wav", ".mp3", ".flac", ".ogg", ".oga", ".m4a", ".aac", ".wma",
    ".opus", ".webm", ".aiff", ".aif", ".mp4", ".mkv", ".mov",
)

# ------------------------------------------------------------- NotebookLM ---
# NotebookLM is strictly optional, and by default every upload is an explicit
# action from the student (the job card's send button). Automatic syncing is
# opt-in via Settings — never the shipped default.
# off    -> never sync automatically (DEFAULT; transcripts are still saved &
#           downloadable, and can be sent manually from the job card)
# auto   -> push each transcript to the CLI's current notebook; if no notebook
#           is active, create a fresh one per lecture (only after the student
#           enables automatic syncing in Settings)
# source -> like auto, but never creates notebooks (push fails if none is active)
NOTEBOOKLM_MODE = _env("NOTEBOOKLM_MODE", "off").lower()
NOTEBOOKLM_NOTEBOOK_ID = _env("NOTEBOOKLM_NOTEBOOK_ID", "") or None
NOTEBOOKLM_TIMEOUT = _env_float("NOTEBOOKLM_TIMEOUT", 300.0)
# Seconds the CLI waits for the human to finish the Google sign-in in the
# browser window (passed to `notebooklm login --browser-timeout`).
NOTEBOOKLM_LOGIN_TIMEOUT = _env_float("NOTEBOOKLM_LOGIN_TIMEOUT", 300.0)
# Extra seconds the app lets the login process live *after* the CLI's own
# browser timeout, so it can finish cookie capture, the storage write, and
# post-login work (e.g. language sync) and report its own outcome. The app's
# kill deadline is LOGIN_TIMEOUT + GRACE and is always reached *after* the
# CLI's internal deadline (the CLI's clock starts later than the app's).
# Raise it on very slow networks; the default covers navigation retries plus
# post-login operations. A timed-out attempt is additionally verified against
# the saved session before being reported as a failure.
NOTEBOOKLM_LOGIN_GRACE = max(0.0, _env_float("NOTEBOOKLM_LOGIN_GRACE", 120.0))
# Browser used for the Google sign-in. Empty = automatic: use a system
# Google Chrome / Microsoft Edge sign-in window if either is installed;
# otherwise import the Google session from another installed browser
# (Firefox, Brave, Chromium, ... — the browser must be signed in to Google).
# Set "chromium" to opt in to the bundled browser (one-time ~150 MB
# download), "chrome"/"msedge" to force a sign-in window, or any supported
# browser name (firefox, brave, edge, safari, arc, vivaldi, opera, ...) to
# import that browser's session directly. (notebooklm-py 0.8.4.)
NOTEBOOKLM_LOGIN_BROWSER = _env("NOTEBOOKLM_LOGIN_BROWSER", "").strip().lower()
# Wall-clock budget (seconds) for `notebooklm auth check` subprocess calls —
# both the post-login verification and the UI status/test-connection checks.
NOTEBOOKLM_AUTH_CHECK_TIMEOUT = _env_float("NOTEBOOKLM_AUTH_CHECK_TIMEOUT", 60.0)
