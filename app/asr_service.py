"""Shenava ASR service: windowed transcription with per-segment timestamps.

Long lectures (> WINDOW_SECONDS) are split at silence boundaries by
:mod:`app.segmentation`; each window is decoded by the int8 RNNT transducer
(model_type ``nemo_transducer`` — required for this NeMo export). Token-level
timestamps from sherpa-onnx map decoded words back onto their VAD segments, so
the pipeline can produce a fully timestamped, structured transcript.
"""
from __future__ import annotations

import bisect
import logging
import math
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

import numpy as np
import sherpa_onnx

from . import config
from .audio_io import ensure_target_rate, load_audio
from .segmentation import Segment, energy_vad, group_into_windows

logger = logging.getLogger(__name__)

ProgressFn = Callable[[float, str], None]


@dataclass
class TranscribedSegment:
    start: float  # seconds (absolute, in the original file)
    end: float
    text: str


@dataclass
class TranscriptionResult:
    segments: list[TranscribedSegment]
    text: str               # clean full transcript (segments joined)
    raw_text: str           # verbatim per-window outputs (legacy/statistics)
    duration_sec: float
    process_sec: float
    window_count: int


class ShenavaASRService:
    """Loads the Shenava model once and transcribes audio on CPU."""

    def __init__(self) -> None:
        logger.info("Loading Shenava model from %s ...", config.MODEL_DIR)
        t0 = time.perf_counter()
        self.recognizer = sherpa_onnx.OfflineRecognizer.from_transducer(
            encoder=config.ENCODER_PATH,
            decoder=config.DECODER_PATH,
            joiner=config.JOINER_PATH,
            tokens=config.TOKENS_PATH,
            model_type=config.MODEL_TYPE,
            num_threads=config.NUM_THREADS,
            sample_rate=config.SAMPLE_RATE,
            feature_dim=config.FEATURE_DIM,
            decoding_method=config.DECODING_METHOD,
        )
        # The recognizer is not thread-safe; the job worker already serializes
        # decoding, this lock additionally protects the legacy sync endpoint.
        self._lock = threading.Lock()
        logger.info(
            "Shenava model loaded in %.1fs (%d threads, %s).",
            time.perf_counter() - t0, config.NUM_THREADS, Path(config.ENCODER_PATH).name,
        )

    # -------------------------------------------------------------- public --
    def transcribe_file(self, path: str | Path, progress: Optional[ProgressFn] = None) -> TranscriptionResult:
        """Convenience: load any supported file and transcribe it."""
        wav, sr = load_audio(path)
        wav, sr = ensure_target_rate(wav, sr)
        return self.transcribe(wav, sr, progress=progress)

    def transcribe(
        self,
        wav: np.ndarray,
        sr: int,
        progress: Optional[ProgressFn] = None,
    ) -> TranscriptionResult:
        """Transcribe a float32 mono waveform at ``config.SAMPLE_RATE``."""
        if wav.ndim > 1:
            wav = wav.mean(axis=1)
        if sr != config.SAMPLE_RATE:
            raise ValueError(f"expected {config.SAMPLE_RATE} Hz audio, got {sr} Hz")
        wav = np.ascontiguousarray(wav, dtype=np.float32)

        duration = len(wav) / sr
        t0 = time.perf_counter()

        if progress:
            progress(0.0, "segmenting")
        segments = self._detect_segments(wav, sr, duration)
        windows = group_into_windows(wav, sr, segments, config.WINDOW_SECONDS)
        logger.info(
            "%.0fs audio: %d speech segment(s) -> %d decode window(s)",
            duration, len(segments), len(windows),
        )

        out_segments: list[TranscribedSegment] = []
        raw_texts: list[str] = []
        for i, win in enumerate(windows):
            raw, seg_texts = self._decode_window(wav, sr, win)
            if raw:
                raw_texts.append(raw)
            out_segments.extend(seg_texts)
            if progress:
                progress((i + 1) / len(windows), f"transcribing {i + 1}/{len(windows)}")

        text = " ".join(s.text for s in out_segments if s.text).strip()
        return TranscriptionResult(
            segments=out_segments,
            text=text,
            raw_text=" ".join(raw_texts).strip(),
            duration_sec=duration,
            process_sec=time.perf_counter() - t0,
            window_count=len(windows),
        )

    # ----------------------------------------------------------- internals --
    def _detect_segments(self, wav: np.ndarray, sr: int, duration: float) -> list[Segment]:
        segs = energy_vad(wav, sr)
        voiced = sum(s.duration for s in segs)
        if not segs or voiced < config.VAD_MIN_SPEECH_RATIO * duration:
            # Pure silence, constant tone, or a VAD miss: decode the whole file
            # as a single segment rather than returning nothing.
            logger.info("VAD found little/no speech (%.1fs voiced of %.1fs) — decoding whole file.", voiced, duration)
            return [Segment(0.0, duration)]
        return segs

    def _decode_window(self, wav: np.ndarray, sr: int, win) -> tuple[str, list[TranscribedSegment]]:
        a = max(0, int(win.start * sr))
        b = min(len(wav), int(math.ceil(win.end * sr)))
        stream = self.recognizer.create_stream()
        stream.accept_waveform(sr, wav[a:b])
        with self._lock:
            self.recognizer.decode_stream(stream)
        result = stream.result
        return (result.text or "").strip(), self._segments_from_result(win, result, a / sr)

    def _segments_from_result(self, win, result, offset_s: float) -> list[TranscribedSegment]:
        """Map a window's decoding onto its VAD segments.

        Primary path: sherpa-onnx returns per-token timestamps for this
        transducer; each token is assigned to the segment containing its time.
        Fallback (no timestamps): split the window text proportionally by
        segment duration.
        """
        tokens = list(getattr(result, "tokens", None) or [])
        stamps = list(getattr(result, "timestamps", None) or [])

        if tokens and stamps and len(tokens) == len(stamps):
            buckets: list[list[str]] = [[] for _ in win.segments]
            starts = [s.start for s in win.segments]
            for tok, ts in zip(tokens, stamps):
                t = offset_s + float(ts)
                i = bisect.bisect_right(starts, t) - 1
                i = max(0, min(i, len(win.segments) - 1))
                if t >= win.segments[i].end and i + 1 < len(win.segments):
                    i += 1  # token sits in a gap just before the next segment
                buckets[i].append(tok)
            out = [
                TranscribedSegment(seg.start, seg.end, "".join(toks).strip())
                for seg, toks in zip(win.segments, buckets)
                if "".join(toks).strip()
            ]
            if out:
                return out

        # ---- fallback: proportional split ----
        text = (result.text or "").strip()
        if not text:
            return []
        words = text.split()
        if not words:
            return []
        total = sum(s.duration for s in win.segments) or 1.0
        cum = np.cumsum([0.0] + [s.duration for s in win.segments]) / total
        out: list[TranscribedSegment] = []
        prev = 0
        for k, seg in enumerate(win.segments):
            end_w = int(round(float(cum[k + 1]) * len(words)))
            piece = words[prev:end_w]
            prev = end_w
            if piece:
                out.append(TranscribedSegment(seg.start, seg.end, " ".join(piece)))
        return out