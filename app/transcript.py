"""Structured-text rendering.

The ASR produces timestamped speech segments; this module turns them into the
artifacts students download and NotebookLM ingests:

  transcript.txt   clean paragraphs + small header  -> pushed to NotebookLM
  transcript.md    same text with timestamped section headings
  transcript.srt   subtitle-style cues (great for review / sharing)
  transcript.json  machine-readable full structure (meta, stats, segments)
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Sequence

from . import config


@dataclass
class Paragraph:
    start: float  # seconds
    text: str


@dataclass
class Meta:
    title: str
    source_name: str
    duration_sec: float
    created_at: datetime = field(default_factory=datetime.now)
    model: str = "Shenava-Koochik v1.5 (sherpa-onnx)"
    extra: dict = field(default_factory=dict)


# ------------------------------------------------------------------ helpers --
def format_clock(seconds: float, *, hours: bool = False) -> str:
    seconds = max(0, int(round(seconds)))
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    if hours or h:
        return f"{h}:{m:02d}:{s:02d}"
    return f"{m:02d}:{s:02d}"


def _srt_timestamp(seconds: float) -> str:
    ms = int(round(max(0.0, seconds) * 1000))
    h, rem = divmod(ms, 3_600_000)
    m, rem = divmod(rem, 60_000)
    s, ms = divmod(rem, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


# --------------------------------------------------------------- paragraphs --
def build_paragraphs(
    segments: Sequence,  # objects with .start / .text (TranscribedSegment)
    *,
    gap_s: float | None = None,
    max_chars: int | None = None,
) -> list[Paragraph]:
    """Group timed segments into readable paragraphs.

    A new paragraph starts after a pause longer than ``gap_s`` or when the
    current paragraph would exceed ``max_chars`` (split at a word boundary).
    """
    gap_s = config.PARAGRAPH_GAP_S if gap_s is None else gap_s
    max_chars = config.PARAGRAPH_MAX_CHARS if max_chars is None else max_chars

    paragraphs: list[Paragraph] = []
    cur_words: list[str] = []
    cur_start: float | None = None
    cur_chars = 0
    prev_end: float | None = None

    def flush() -> None:
        nonlocal cur_words, cur_start, cur_chars
        if cur_words and cur_start is not None:
            paragraphs.append(Paragraph(cur_start, " ".join(cur_words)))
        cur_words, cur_start, cur_chars = [], None, 0

    for seg in segments:
        text = (seg.text or "").strip()
        if not text:
            continue
        words = text.split()
        if not words:
            continue

        if prev_end is not None and seg.start - prev_end > gap_s:
            flush()
        if cur_start is None:
            cur_start = seg.start

        for w in words:
            if cur_chars + len(w) + 1 > max_chars and cur_words:
                flush()
                cur_start = seg.start
                # keep the paragraph anchored at the first word we actually emit
            cur_words.append(w)
            cur_chars += len(w) + 1
        prev_end = seg.end

    flush()
    return paragraphs


# ------------------------------------------------------------------- render ---
def _header_lines(meta: Meta) -> list[str]:
    return [
        f"Title: {meta.title}",
        f"Source: {meta.source_name}",
        f"Duration: {format_clock(meta.duration_sec, hours=True)}",
        f"Date: {meta.created_at.strftime('%Y-%m-%d %H:%M')}",
        (
            "Note: this transcript was generated automatically from class audio with the "
            "Shenava-Koochik v1.5 speech model. Minor recognition errors are possible."
        ),
    ]


def transcript_txt(paragraphs: Sequence[Paragraph], meta: Meta) -> str:
    """Clean plain-text transcript (what gets pushed to NotebookLM)."""
    lines = ["=" * 60]
    lines.extend(_header_lines(meta))
    lines.append("=" * 60)
    lines.append("")
    for p in paragraphs:
        lines.append(p.text)
        lines.append("")
    return "\n".join(lines).strip() + "\n"


def transcript_md(paragraphs: Sequence[Paragraph], meta: Meta) -> str:
    """Markdown version with timestamped section headings."""
    out: list[str] = [f"# {meta.title}", ""]
    out.append("| | |")
    out.append("|---|---|")
    out.append(f"| Source | `{meta.source_name}` |")
    out.append(f"| Duration | {format_clock(meta.duration_sec, hours=True)} |")
    out.append(f"| Date | {meta.created_at.strftime('%Y-%m-%d %H:%M')} |")
    out.append(f"| Model | {meta.model} |")
    out.append("")
    out.append("---")
    out.append("")
    for i, p in enumerate(paragraphs, 1):
        out.append(f"## Section {i} · `{format_clock(p.start, hours=True)}`")
        out.append("")
        out.append(p.text)
        out.append("")
    return "\n".join(out).strip() + "\n"


def _split_cue(text: str, max_s: float, cue_s: float) -> list[tuple[float, str]]:
    """Split a long cue into pieces whose estimated durations are <= max_s."""
    words = text.split()
    if cue_s <= max_s or not words:
        return [(0.0, text)]
    total_chars = max(1, len(text))
    pieces: list[tuple[float, str]] = []
    cur: list[str] = []
    cur_chars = 0
    for w in words:
        if cur and (cur_chars + len(w) + 1) / total_chars * cue_s > max_s:
            pieces.append((" ".join(cur)))
            cur, cur_chars = [], 0
        cur.append(w)
        cur_chars += len(w) + 1
    if cur:
        pieces.append(" ".join(cur))
    if not pieces:
        return [(0.0, text)]
    # proportional timestamps inside the cue
    out: list[tuple[float, str]] = []
    acc = 0.0
    total_p = max(1, sum(len(p) for p in pieces))
    for p in pieces:
        share = len(p) / total_p * cue_s
        out.append((acc, p))
        acc += share
    return out


def transcript_srt(segments: Sequence, *, max_cue_s: float | None = None) -> str:
    """Subtitle file from timed segments; long cues are split at word boundaries."""
    max_cue_s = config.SRT_MAX_CUE_S if max_cue_s is None else max_cue_s
    cues: list[tuple[float, float, str]] = []
    for seg in segments:
        text = (seg.text or "").strip()
        if not text:
            continue
        start, end = float(seg.start), float(seg.end)
        if end - start < 0.3:
            end = start + 0.3
        for offset, piece in _split_cue(text, max_cue_s, end - start):
            cues.append((start + offset, start + max(offset + 0.3, offset + (end - start) * len(piece) / max(1, len(text))), piece))

    lines: list[str] = []
    for i, (start, end, text) in enumerate(cues, 1):
        lines.append(str(i))
        lines.append(f"{_srt_timestamp(start)} --> {_srt_timestamp(end)}")
        lines.append(text)
        lines.append("")
    return "\n".join(lines)


def transcript_json(
    paragraphs: Sequence[Paragraph],
    segments: Sequence,
    meta: Meta,
    stats: dict | None = None,
) -> str:
    """Machine-readable transcript (full structure incl. timestamps)."""
    payload = {
        "meta": {
            "title": meta.title,
            "source_name": meta.source_name,
            "duration_sec": round(meta.duration_sec, 2),
            "created_at": meta.created_at.isoformat(timespec="seconds"),
            "model": meta.model,
            **meta.extra,
        },
        "stats": stats or {},
        "paragraphs": [
            {"start": round(p.start, 2), "text": p.text} for p in paragraphs
        ],
        "segments": [
            {
                "start": round(float(s.start), 2),
                "end": round(float(s.end), 2),
                "text": s.text,
            }
            for s in segments
        ],
    }
    return json.dumps(payload, ensure_ascii=False, indent=2)


# ------------------------------------------------------------------- output ---
def save_outputs(
    out_dir: Path,
    paragraphs: Sequence[Paragraph],
    segments: Sequence,
    meta: Meta,
    stats: dict | None = None,
) -> dict[str, Path]:
    """Write txt/md/srt/json into ``out_dir``; returns {format: path}."""
    out_dir.mkdir(parents=True, exist_ok=True)
    files = {
        "txt": out_dir / "transcript.txt",
        "md": out_dir / "transcript.md",
        "srt": out_dir / "transcript.srt",
        "json": out_dir / "transcript.json",
    }
    files["txt"].write_text(transcript_txt(paragraphs, meta), encoding="utf-8")
    files["md"].write_text(transcript_md(paragraphs, meta), encoding="utf-8")
    files["srt"].write_text(transcript_srt(segments), encoding="utf-8")
    files["json"].write_text(transcript_json(paragraphs, segments, meta, stats), encoding="utf-8")
    return files