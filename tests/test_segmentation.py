"""Unit tests for app.segmentation — pure numpy, no model or audio files."""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.segmentation import (  # noqa: E402
    Segment,
    energy_vad,
    frame_energy_db,
    group_into_windows,
    split_long_segment,
)

SR = 16000


def _silence(seconds: float) -> np.ndarray:
    return np.zeros(int(seconds * SR), dtype=np.float32)


def _speech(seconds: float, amp: float = 0.3, seed: int = 0) -> np.ndarray:
    """Speech-like signal: amplitude-modulated noise (syllable on/off pattern)."""
    rng = np.random.default_rng(seed)
    n = int(seconds * SR)
    t = np.arange(n) / SR
    env = 0.5 + 0.5 * np.sign(np.sin(2 * np.pi * 3.0 * t))
    return (rng.standard_normal(n) * amp * env).astype(np.float32)


def test_frame_energy_db_shape():
    wav = _speech(1.0)
    db, hop_s = frame_energy_db(wav, SR)
    assert db.size > 0
    assert abs(hop_s - 0.01) < 1e-9
    assert db.size == (len(wav) - 400) // 160 + 1


def test_energy_vad_finds_bursts():
    wav = np.concatenate([
        _silence(1.0), _speech(3.0, seed=1), _silence(2.0), _speech(4.0, seed=2), _silence(1.0),
    ])
    segs = energy_vad(wav, SR)
    assert len(segs) == 2, segs
    assert abs(segs[0].start - 1.0) < 0.6
    assert abs(segs[0].end - 4.0) < 0.6
    assert abs(segs[1].start - 6.0) < 0.6
    assert abs(segs[1].end - 10.0) < 0.6


def test_energy_vad_pure_silence_returns_empty():
    assert energy_vad(_silence(3.0), SR) == []


def test_energy_vad_drops_short_blips():
    wav = np.concatenate([_silence(2.0), _speech(0.05, seed=3), _silence(2.0)])
    assert energy_vad(wav, SR) == []


def test_energy_vad_short_pause_stays_one_segment():
    # a 0.2 s pause (< min_silence 0.5) must NOT split the utterance
    wav = np.concatenate([_speech(2.0, seed=4), _silence(0.2), _speech(2.0, seed=4)])
    segs = energy_vad(wav, SR)
    assert len(segs) == 1, segs


def test_split_long_segment_contiguous():
    wav = _speech(100.0, seed=5)
    pieces = split_long_segment(wav, SR, Segment(0.0, 100.0), max_s=45.0)
    assert len(pieces) == 3
    for p in pieces:
        assert p.duration <= 45.5, p
    assert abs(pieces[0].start) < 1e-6
    assert abs(pieces[-1].end - 100.0) < 1e-6
    for a, b in zip(pieces, pieces[1:]):
        assert abs(a.end - b.start) < 1e-6


def test_split_short_segment_untouched():
    wav = _speech(12.0, seed=6)
    seg = Segment(1.0, 11.0)
    assert split_long_segment(wav, SR, seg, max_s=45.0) == [seg]


def test_group_into_windows_respects_max():
    wav = np.zeros(70 * SR, dtype=np.float32)
    segs = [Segment(0.0, 20.0), Segment(21.0, 41.0), Segment(42.0, 62.0)]
    windows = group_into_windows(wav, SR, segs, max_window_s=45.0)
    assert len(windows) == 2
    assert len(windows[0].segments) == 2  # 0-20 and 21-41 fit in one 45s window
    assert len(windows[1].segments) == 1
    for w in windows:
        assert w.end - w.start <= 45.0 + 1e-6
        assert w.segments[0].start >= w.start - 1e-9
        assert w.segments[-1].end <= w.end + 1e-9


def test_group_into_windows_splits_long_segment():
    wav = _speech(120.0, seed=7)
    segs = [Segment(0.0, 120.0)]
    windows = group_into_windows(wav, SR, segs, max_window_s=45.0)
    assert len(windows) >= 3
    for w in windows:
        assert w.end - w.start <= 45.5