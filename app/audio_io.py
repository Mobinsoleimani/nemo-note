"""Audio input: any supported container/codec -> float32 mono @ 16 kHz.

Strategy (works on a plain student laptop, no GPU, no cloud):
  1. libsndfile (via ``soundfile``) natively reads wav / flac / ogg / mp3.
  2. Anything else (m4a, aac, webm, wma, mp4, mkv, ...) or any libsndfile
     failure falls back to ffmpeg, which also extracts audio from video.
  3. Resampling to 16 kHz uses ffmpeg when available (high quality); otherwise
     a numpy linear-interpolation fallback keeps the app runnable without ffmpeg.
"""
from __future__ import annotations

import io
import logging
import shutil
import subprocess
from pathlib import Path

import numpy as np
import soundfile as sf

from . import config

logger = logging.getLogger(__name__)


class AudioError(ValueError):
    """Raised when audio cannot be decoded or is empty."""


def ffmpeg_available() -> bool:
    return shutil.which("ffmpeg") is not None


def _ffmpeg_decode(source: str | Path) -> bytes:
    """Decode any file to 16 kHz mono PCM wav bytes using ffmpeg."""
    cmd = [
        "ffmpeg", "-hide_banner", "-loglevel", "error",
        "-i", str(source),
        "-vn",                                    # ignore video streams
        "-ac", "1",
        "-ar", str(config.SAMPLE_RATE),
        "-f", "wav", "-acodec", "pcm_s16le",
        "pipe:1",
    ]
    proc = subprocess.run(cmd, capture_output=True)
    if proc.returncode != 0:
        detail = proc.stderr.decode(errors="replace").strip()
        raise AudioError(f"ffmpeg could not decode the file: {detail or 'unknown error'}")
    return proc.stdout


def _resample_linear(wav: np.ndarray, sr: int, target_sr: int) -> np.ndarray:
    duration = len(wav) / sr
    n_out = int(round(duration * target_sr))
    t_old = np.arange(len(wav), dtype=np.float64) / sr
    t_new = np.arange(n_out, dtype=np.float64) / target_sr
    return np.interp(t_new, t_old, wav).astype(np.float32)


def ensure_target_rate(wav: np.ndarray, sr: int) -> tuple[np.ndarray, int]:
    """Return the waveform resampled to config.SAMPLE_RATE (mono float32)."""
    if wav.ndim > 1:
        wav = wav.mean(axis=1)
    if sr == config.SAMPLE_RATE:
        return np.ascontiguousarray(wav, dtype=np.float32), sr

    if ffmpeg_available():
        try:
            pcm = _ffmpeg_decode_bytes(wav, sr)
            out, out_sr = sf.read(io.BytesIO(pcm), dtype="float32")
            if out.ndim > 1:
                out = out.mean(axis=1)
            return np.ascontiguousarray(out, dtype=np.float32), out_sr
        except Exception as exc:  # pragma: no cover - ffmpeg edge cases
            logger.warning("ffmpeg resample failed (%s); using linear interpolation", exc)

    logger.warning("Resampling %d Hz -> %d Hz without ffmpeg (linear interpolation).", sr, config.SAMPLE_RATE)
    return _resample_linear(wav, sr, config.SAMPLE_RATE), config.SAMPLE_RATE


def _ffmpeg_decode_bytes(wav: np.ndarray, sr: int) -> bytes:
    """Round-trip a float array through ffmpeg for high-quality resampling."""
    pcm_in = (np.clip(wav, -1.0, 1.0) * 32767).astype(np.int16).tobytes()
    cmd = [
        "ffmpeg", "-hide_banner", "-loglevel", "error",
        "-f", "s16le", "-ar", str(sr), "-ac", "1", "-i", "pipe:0",
        "-ac", "1", "-ar", str(config.SAMPLE_RATE),
        "-f", "wav", "-acodec", "pcm_s16le",
        "pipe:1",
    ]
    proc = subprocess.run(cmd, input=pcm_in, capture_output=True)
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.decode(errors="replace").strip() or "ffmpeg failed")
    return proc.stdout


def load_audio(path: str | Path) -> tuple[np.ndarray, int]:
    """Load any supported audio/video file as (float32 mono waveform, sample rate).

    The waveform is *not* resampled here; call :func:`ensure_target_rate` afterwards.
    """
    path = Path(path)
    if not path.is_file():
        raise AudioError(f"file not found: {path}")

    try:
        wav, sr = sf.read(str(path), dtype="float32", always_2d=True)
        if wav.shape[0] == 0:
            raise AudioError("the audio file is empty")
        wav = wav.mean(axis=1)  # mono mixdown
        return np.ascontiguousarray(wav, dtype=np.float32), int(sr)
    except AudioError:
        raise
    except Exception as sf_err:
        logger.info("libsndfile could not read '%s' (%s); trying ffmpeg", path.name, sf_err)
        if not ffmpeg_available():
            raise AudioError(
                f"Could not read '{path.name}' ({sf_err}). "
                "Install ffmpeg for full format support (m4a / mp4 / webm / ...)."
            ) from sf_err

    pcm = _ffmpeg_decode(path)
    wav, sr = sf.read(io.BytesIO(pcm), dtype="float32")
    if wav.ndim > 1:
        wav = wav.mean(axis=1)
    if len(wav) == 0:
        raise AudioError("the audio file is empty or has no audio stream")
    return np.ascontiguousarray(wav, dtype=np.float32), int(sr)