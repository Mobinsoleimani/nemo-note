"""Silence-aware segmentation for long lectures.

Pure-numpy helpers (no model downloads, no sherpa-onnx import) so they are
trivial to unit-test. The pipeline is:

    waveform -> energy_vad()        speech/silence segments (exact timestamps)
             -> split_long_segment() over-long utterances cut at quiet points
             -> group_into_windows()  pack segments into <= WINDOW_SECONDS windows

Because windows are cut at silences, no overlap/dedup gymnastics are needed and
the full-context ASR keeps maximal accuracy per window.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from . import config


@dataclass(frozen=True)
class Segment:
    """A span of speech, in seconds (start inclusive, end exclusive)."""

    start: float
    end: float

    @property
    def duration(self) -> float:
        return self.end - self.start


@dataclass
class Window:
    """A contiguous slice of audio handed to the ASR in one decode call."""

    start: float
    end: float
    segments: list[Segment]  # the VAD segments covered by this window


# ------------------------------------------------------------------ energy ---
def frame_energy_db(
    wav: np.ndarray,
    sr: int,
    frame_ms: float = 25.0,
    hop_ms: float = 10.0,
) -> tuple[np.ndarray, float]:
    """Short-time RMS energy in dB, one value per hop. Returns (db, hop_seconds).

    Computed in ~20 s blocks so a 60-minute lecture stays within a few MB of
    temporary memory instead of materializing one giant frame matrix.
    """
    frame = max(1, int(sr * frame_ms / 1000))
    hop = max(1, int(sr * hop_ms / 1000))
    n = len(wav)
    if n < frame:
        return np.array([], dtype=np.float64), hop / sr

    n_frames = (n - frame) // hop + 1
    out = np.empty(n_frames, dtype=np.float64)
    frames_per_block = max(1, int(20.0 * sr) // hop)

    s0 = 0
    while s0 < n_frames:
        s1 = min(n_frames, s0 + frames_per_block)
        base = s0 * hop
        end = min(n, (s1 - 1) * hop + frame)
        seg = wav[base:end]
        m = s1 - s0
        windows = np.lib.stride_tricks.sliding_window_view(seg, frame)[::hop][:m]
        out[s0:s1] = np.sqrt((windows.astype(np.float64) ** 2).mean(axis=1))
        s0 = s1

    return 20.0 * np.log10(out + 1e-10), hop / sr


def _merge_segments(segments: list[Segment], min_gap_s: float) -> list[Segment]:
    """Merge segments whose gap is smaller than min_gap_s (and clamp overlaps)."""
    if not segments:
        return []
    merged = [segments[0]]
    for seg in segments[1:]:
        last = merged[-1]
        if seg.start - last.end < min_gap_s:
            merged[-1] = Segment(last.start, max(last.end, seg.end))
        else:
            merged.append(seg)
    return merged


def energy_vad(
    wav: np.ndarray,
    sr: int,
    *,
    margin_db: float | None = None,
    hysteresis_db: float | None = None,
    min_speech_s: float | None = None,
    min_silence_s: float | None = None,
    pad_s: float | None = None,
) -> list[Segment]:
    """Adaptive energy-based voice activity detection.

    The speech threshold is estimated per file: noise floor (15th percentile of
    frame energy) plus a margin over the gap to the loud frames, so quiet
    recordings and noisy classrooms are both handled. A dual threshold with a
    minimum-silence hangover prevents one breath from splitting a sentence.

    Returns an empty list when no speech is detected (the caller decides the
    fallback, e.g. decoding the whole file).
    """
    margin_db = config.VAD_MARGIN_DB if margin_db is None else margin_db
    hysteresis_db = config.VAD_HYSTERESIS_DB if hysteresis_db is None else hysteresis_db
    min_speech_s = config.VAD_MIN_SPEECH_S if min_speech_s is None else min_speech_s
    min_silence_s = config.VAD_MIN_SILENCE_S if min_silence_s is None else min_silence_s
    pad_s = config.VAD_PAD_S if pad_s is None else pad_s

    db, hop_s = frame_energy_db(wav, sr)
    if db.size == 0:
        return []

    noise = float(np.percentile(db, 15))
    above = db[db > noise + 3.0]
    speech_level = float(np.percentile(above, 80)) if above.size >= 10 else noise + 12.0
    thr = noise + max(margin_db, 0.45 * (speech_level - noise))
    hi_thr = thr + hysteresis_db
    lo_thr = thr - hysteresis_db

    min_speech_frames = max(1, int(round(min_speech_s / hop_s)))
    min_silence_frames = max(1, int(round(min_silence_s / hop_s)))
    duration = len(wav) / sr

    segments: list[Segment] = []
    in_speech = False
    start_frame = -1
    last_active = -1
    silence_run = 0

    for i in range(db.size):
        v = db[i]
        if v > lo_thr:
            last_active = i
            if not in_speech and v >= hi_thr:
                in_speech = True
                start_frame = i
            silence_run = 0
        elif in_speech:
            silence_run += 1
            if silence_run >= min_silence_frames:
                if last_active - start_frame + 1 >= min_speech_frames:
                    segments.append(Segment(start_frame * hop_s, (last_active + 1) * hop_s))
                in_speech = False
                silence_run = 0

    if in_speech and last_active - start_frame + 1 >= min_speech_frames:
        segments.append(Segment(start_frame * hop_s, (last_active + 1) * hop_s))

    # Pad segments slightly (captures soft onsets/offsets) and merge anything
    # the padding causes to overlap.
    padded = [
        Segment(max(0.0, s.start - pad_s), min(duration, s.end + pad_s))
        for s in segments
    ]
    return _merge_segments(padded, min_gap_s=pad_s)


# ------------------------------------------------------- long-utterance cut ---
def _quietest_cut_sample(wav: np.ndarray, sr: int, lo: int, hi: int) -> int:
    """Sample index of the quietest 100 ms frame within [lo, hi) of ``wav``."""
    win = max(1, sr // 10)
    lo = max(0, lo)
    hi = min(len(wav), hi)
    if hi - lo < win:
        return (lo + hi) // 2
    n = (hi - lo) // win
    idx = np.arange(n)[:, None] * win + np.arange(win)[None, :]
    rms = np.sqrt((wav[lo:][idx].astype(np.float64) ** 2).mean(axis=1))
    return lo + int(np.argmin(rms)) * win


def split_long_segment(
    wav: np.ndarray,
    sr: int,
    seg: Segment,
    max_s: float,
    search_s: float = 3.0,
) -> list[Segment]:
    """Split a segment longer than ``max_s`` at its quietest points.

    ``wav`` is the full waveform and ``seg`` carries absolute timestamps.
    Each nominal boundary ``start + k*max_s`` is nudged to the quietest frame
    within ``search_s`` *before* it, so pieces never exceed ``max_s`` and cuts
    land inside silences instead of through words.
    """
    if seg.duration <= max_s:
        return [seg]

    s_idx = max(0, int(seg.start * sr))
    e_idx = min(len(wav), int(seg.end * sr))
    if e_idx - s_idx < sr:  # degenerate
        return [seg]

    min_sep = max(1, int(0.5 * sr))   # never cut closer than 0.5 s to a piece edge
    search = int(search_s * sr)
    window = int(max_s * sr)

    cuts: list[int] = []
    cur = s_idx
    while True:
        nominal = cur + window
        if nominal >= e_idx:
            break
        lo = max(cur + min_sep, nominal - search)
        hi = nominal
        if hi <= lo:
            break
        cut = _quietest_cut_sample(wav, sr, lo, hi)
        if cut <= cur:  # guarantee forward progress
            cut = min(cur + min_sep, e_idx - 1)
        if cut >= e_idx:
            break
        cuts.append(cut)
        cur = cut

    bounds = [s_idx, *cuts, e_idx]
    return [
        Segment(bounds[i] / sr, bounds[i + 1] / sr)
        for i in range(len(bounds) - 1)
        if bounds[i + 1] > bounds[i]
    ]


# ------------------------------------------------------------ window group ---
def group_into_windows(
    wav: np.ndarray,
    sr: int,
    segments: list[Segment],
    max_window_s: float | None = None,
) -> list[Window]:
    """Pack consecutive VAD segments into decode windows of <= max_window_s."""
    max_window_s = config.WINDOW_SECONDS if max_window_s is None else max_window_s

    expanded: list[Segment] = []
    for seg in segments:
        if seg.duration > max_window_s:
            # split_long_segment indexes the full waveform with absolute times
            expanded.extend(split_long_segment(wav, sr, seg, max_window_s))
        else:
            expanded.append(seg)

    windows: list[Window] = []
    current: list[Segment] = []
    for seg in expanded:
        if not current or (seg.end - current[0].start) <= max_window_s:
            current.append(seg)
        else:
            windows.append(Window(current[0].start, current[-1].end, current))
            current = [seg]
    if current:
        windows.append(Window(current[0].start, current[-1].end, current))
    return windows