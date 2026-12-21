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

# ------------------------------------------------------- study notes (LLM) ---
# Structured study notes work fully offline and deterministically (Basic
# Notes). An optional LLM provider can enrich explanations/objectives/
# questions — it is DISABLED by default and never called unless enabled and
# fully configured here (no silent external calls, no paid service implied).
# The provider speaks the OpenAI-compatible chat-completions protocol, which
# covers local runners (Ollama http://localhost:11434/v1, LM Studio
# http://localhost:1234/v1) and cloud APIs alike.
NOTES_LLM_ENABLED = _env("NOTES_LLM_ENABLED", "").strip().lower() in ("1", "true", "yes", "on")
NOTES_LLM_BASE_URL = _env("NOTES_LLM_BASE_URL", "").strip()
NOTES_LLM_API_KEY = _env("NOTES_LLM_API_KEY", "").strip()
NOTES_LLM_MODEL = _env("NOTES_LLM_MODEL", "").strip()
NOTES_LLM_TIMEOUT = _env_float("NOTES_LLM_TIMEOUT", 120.0)
# Output language for generated notes: "" = auto-detect from the transcript
# (Persian vs Latin script), "fa" = Persian, "en" = English.
NOTES_LANG = _env("NOTES_LANG", "").strip().lower()
