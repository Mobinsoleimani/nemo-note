"""Unit tests for app.transcript rendering (no model needed)."""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.transcript import (  # noqa: E402
    Meta,
    _srt_timestamp,
    build_paragraphs,
    format_clock,
    transcript_json,
    transcript_md,
    transcript_srt,
    transcript_txt,
)


class Seg:
    """Duck-typed stand-in for asr_service.TranscribedSegment."""

    def __init__(self, start: float, end: float, text: str):
        self.start = start
        self.end = end
        self.text = text


def _meta() -> Meta:
    return Meta(title="t", source_name="s.wav", duration_sec=5)


def test_format_clock():
    assert format_clock(0) == "00:00"
    assert format_clock(65) == "01:05"
    assert format_clock(3665, hours=True) == "1:01:05"


def test_srt_timestamp_format():
    assert _srt_timestamp(0) == "00:00:00,000"
    assert _srt_timestamp(3661.5) == "01:01:01,500"


def test_build_paragraphs_gap_split():
    segs = [Seg(0, 5, "a b"), Seg(5.5, 10, "c d"), Seg(20, 25, "e f")]
    paras = build_paragraphs(segs, gap_s=1.5, max_chars=1000)
    assert len(paras) == 2
    assert paras[0].text == "a b c d"
    assert paras[1].start == 20
    assert paras[1].text == "e f"


def test_build_paragraphs_max_chars_splits_at_words():
    segs = [Seg(0, 100, " ".join(["word"] * 500))]
    paras = build_paragraphs(segs, gap_s=99, max_chars=100)
    assert len(paras) >= 3
    for p in paras:
        assert len(p.text) <= 105


def test_build_paragraphs_skips_empty():
    segs = [Seg(0, 5, ""), Seg(6, 9, "   "), Seg(10, 15, "ok")]
    paras = build_paragraphs(segs)
    assert len(paras) == 1
    assert paras[0].text == "ok"


def test_srt_basic_format():
    segs = [Seg(0.0, 2.5, "سلام"), Seg(3.0, 6.0, "دنیا")]
    srt = transcript_srt(segs)
    lines = srt.strip().splitlines()
    assert lines[0] == "1"
    assert lines[1] == "00:00:00,000 --> 00:00:02,500"
    assert lines[2] == "سلام"
    assert lines[3] == ""
    assert lines[4] == "2"


def test_srt_long_cue_split():
    text = " ".join(["کلمه"] * 400)
    srt = transcript_srt([Seg(0, 60, text)], max_cue_s=5)
    assert srt.count("-->") >= 5


def test_renderers():
    segs = [Seg(0, 5, "سلام دنیا")]
    meta = _meta()
    paras = build_paragraphs(segs)

    txt = transcript_txt(paras, meta)
    assert "Title: t" in txt
    assert "سلام دنیا" in txt

    md = transcript_md(paras, meta)
    assert md.startswith("# t")
    assert "Section 1" in md
    assert "سلام دنیا" in md

    data = json.loads(transcript_json(paras, segs, meta, {"rtf": 0.1}))
    assert data["stats"]["rtf"] == 0.1
    assert data["segments"][0]["text"] == "سلام دنیا"
    assert data["meta"]["duration_sec"] == 5