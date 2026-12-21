"""Structured study notes: cleaning, topic segmentation, grounded generation.

Pipeline (deterministic, offline, stdlib-only — no new dependencies):

    raw ASR segments
      -> clean_transcript()   punctuation/paragraph/repetition cleanup,
                              timestamps preserved, raw transcript untouched
      -> segment_sections()   topics + optional subtopics from silence gaps
                              and discourse cues, size-capped, tiny spans merged
      -> extract per section  definitions / examples / formulas / key points /
                              important notes, each tied to its source sentence
      -> build_basic_notes()  full schema-1.0 notes object (extractive, so
                              nothing is fabricated and nothing is lost: the
                              full cleaned text stays in the section prose)
      -> validate_notes()     structural validation before saving

An optional LLM provider (see app.notes_llm) can enrich explanations,
objectives and questions on top of this skeleton; without it — or on any
provider failure — the Basic Notes above are produced and saved. Nothing in
this module talks to any network service.

Accuracy rules implemented here (mandatory per product spec):
  * no fabricated content — every generated item quotes or derives from the
    transcript (summaries/questions are extractive);
  * uncertainty is preserved, never smoothed over (``uncertain`` flags,
    "unclear in the source recording" markers);
  * supplementary (non-transcript) content may only arrive through the LLM
    layer and must carry ``supplementary: true`` — rendered with the exact
    label required by the spec.
"""
from __future__ import annotations

import html
import os
import re
import tempfile
from dataclasses import dataclass, field
from datetime import datetime
from typing import Callable, Optional, Sequence

# ---------------------------------------------------------------- constants --
SCHEMA_VERSION = "1.0"

# Exact label required by the spec for non-lecture (supplementary) content.
SUPPLEMENTARY_LABEL = "Supplementary Explanation — Not explicitly stated in the lecture."

# Segmentation thresholds (seconds unless noted).
TOPIC_GAP_S = 5.0        # silence this long between segments: strong boundary
WEAK_GAP_S = 2.0         # shorter silence: boundary only with a discourse cue
MAX_TOPIC_S = 600.0      # split any larger span at its best internal boundary
# Tiny-span merging is sentence-count based (a 3-sentence topic is a real
# topic even in a short lecture); the duration rule only catches fragments.
MIN_TOPIC_SENTENCES = 3
TINY_TOPIC_S = 20.0
MAX_SUBTOPIC_S = 240.0   # split larger topics into subtopics
MIN_SUBTOPIC_SENTENCES = 2
TINY_SUBTOPIC_S = 15.0
MAX_SUBTOPIC_SENTENCES = 36

# Discourse cues. Both common spellings are listed where a zero-width
# non-joiner (ZWNJ, ‌) may or may not appear — ASR output varies.
STRONG_TOPIC_CUES = (
    # Persian
    "مورد بعد", "مبحث بعد", "سرفصل", "فصل بعد", "بخش بعد", "مطلب بعدی",
    "حالا می‌رویم", "حالا میرویم", "حالا می رویم", "بریم سراغ", "بریم سراغ",
    "در ادامه",
    # English
    "next topic", "moving on", "let's talk about", "lets talk about",
    "now let's", "now lets", "part two", "part three", "next section",
    "next slide", "let's look at", "lets look at",
)
WEAK_TOPIC_CUES = (
    "حالا", "خب", "پس", "بعدش", "بعد از آن", "در مورد", "درباره", "مورد",
    "now", "so", "okay", "alright", "then", "also", "another", "next",
)

DEF_CUES = (
    "تعریف", "یعنی", "معنی", "نامیده می‌شود", "نامیده میشود", "خوانده می‌شود",
    "اصطلاح", "definition", "defined as", "refers to", "means", "we call",
    "called", "is named", "named after",
)
EXAMPLE_CUES = (
    "مثال", "به عنوان مثال", "نمونه", "برای نمونه", "بگذارید", "فرض کنید",
    "for example", "for instance", "e.g.", "example", "such as", "suppose",
    "imagine", "let's consider", "lets consider",
)
FORMULA_CUES = (
    "فرمول", "معادله", "رابطه", "محاسبه می‌شود", "محاسبه میشود", "برابر است",
    "formula", "equation", "equals", "is equal", "expressed as",
    "calculated by", "given by",
)
_MATH_SYMBOLS_RE = re.compile(r"[=×÷±√∑∫≤≥≠∂∇πΔΣΩ]")
_FORMULA_SHAPE_RE = re.compile(r"\b[\w\(\)]+\s*=\s*[\w\(\)\.\+\-\*/]+")
EMPHASIS_CUES = (
    "مهم", "دقت کنید", "دقتکنید", "دقت", "توجه", "حواستان", "حواشتان",
    "یادتان باشد", "فراموش نکنید", "کلیدی",
    "important", "note that", "remember", "key point", "crucial",
    "pay attention", "make sure", "main idea",
)
EXAM_CUES = ("امتحان", "ارزشیابی", "آزمون", "exam", "quiz", "midterm", "final exam")
WARNING_CUES = (
    "اشتباه", "مراقب", "تفاوت", "مواظب", "مایل شوید", "warning", "careful",
    "don't confuse", "do not confuse", "mistake", "common mistake",
    "difference between", "distinguish", "confuse",
)

# Small bilingual stoplists for titles/keywords (kept deliberately short).
FA_STOP = {
    "که", "از", "به", "در", "این", "آن", "را", "ما", "است", "هست", "نیست",
    "بود", "بوده", "شده", "هم", "یک", "با", "برای", "تا", "اگر", "ولی",
    "اما", "بنابراین", "همچنین", "هر", "خیلی", "بسیار", "مورد", "درباره",
    "باره", "چون", "پس", "قبل", "بعد", "دیگر", "چیز", "کسی", "هیچ", "همه",
    "کرد", "کردن", "کنید", "باشید", "توان", "توانید", "می", "نمی", "اینکه",
    "وقتی", "زمان", "طی", "نظر", "روی", "دیروز", "امروز", "فردا", "بیشتر",
    "کمتر", "خوب", "بدون", "against",
}
EN_STOP = {
    "the", "a", "an", "is", "are", "was", "were", "be", "been", "to", "of",
    "and", "in", "on", "at", "for", "with", "as", "that", "this", "these",
    "those", "it", "its", "we", "you", "they", "he", "she", "i", "not", "no",
    "do", "does", "did", "can", "could", "will", "would", "should", "may",
    "might", "have", "has", "had", "so", "if", "then", "than", "now", "okay",
    "alright", "well", "just", "about", "from", "by", "up", "down", "out",
    "off", "over", "under", "again", "more", "most", "other", "some", "such",
    "only", "very", "too", "also", "here", "there", "when", "where", "why",
    "how", "what", "which", "who", "while", "during", "before", "after",
    "between", "into", "through", "because", "however", "therefore", "thus",
    "let", "lets", "go", "going", "come", "like", "get", "make", "made",
    "one", "two", "first", "second", "next", "part", "way", "actually",
    "basically", "kind", "sort", "thing", "things", "right", "left",
}
STOPWORDS = FA_STOP | EN_STOP

_TOKEN_RE = re.compile(r"[\w\u200c]+", re.UNICODE)
_WS_RE = re.compile(r"[ \t\r\f\v\u00a0]+")
_PUNCT_COLLAPSE = (("؟؟", "؟"), ("!!", "!"), ("،،", "،"), (";;", ";"))
_SENT_SPLIT_RE = re.compile(r"(?<=[.؟!?…])\s+")
_ARABIC_RANGE_RE = re.compile(
    "[\u0600-\u06FF\u0750-\u077F\uFB50-\uFDFF\uFE70-\uFEFF]"
)
_LATIN_RANGE_RE = re.compile("[A-Za-z]")


# ------------------------------------------------------------ data types ----
@dataclass
class Sentence:
    """One cleaned sentence with its provenance in the raw transcript."""

    text: str
    start: float
    end: float
    seg: int                    # index into the raw ASR segment list
    uncertain: bool = False     # possibly incomplete/garbled — preserved, flagged
    para_start: bool = True     # begins a new paragraph (gap-based)


@dataclass
class CleanedTranscript:
    sentences: list[Sentence] = field(default_factory=list)
    stats: dict = field(default_factory=dict)


@dataclass
class Section:
    """A topic (or subtopic) span of the cleaned transcript."""

    key: str
    title: str
    start: float
    end: float
    sentences: list[Sentence] = field(default_factory=list)
    level: str = "topic"            # "topic" | "subtopic"
    parent: Optional[str] = None


# ------------------------------------------------------------- utilities ----
def format_ts(seconds: Optional[float]) -> str:
    """Human clock stamp: H:MM:SS (or MM:SS under an hour). Empty for None."""
    if seconds is None:
        return ""
    seconds = max(0, int(round(float(seconds))))
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


def detect_language(text: str) -> str:
    """'fa' when the text is mostly Arabic-script, else 'en'."""
    arabic = len(_ARABIC_RANGE_RE.findall(text or ""))
    latin = len(_LATIN_RANGE_RE.findall(text or ""))
    if arabic + latin == 0:
        return "en"
    return "fa" if arabic >= latin else "en"


def _tokens(text: str) -> list[str]:
    return [t for t in _TOKEN_RE.findall(text or "") if len(t) > 1]


def _content_tokens(text: str) -> list[str]:
    return [t for t in _tokens(text) if t not in STOPWORDS]


def _contains_cue(text_lower: str, cues: Sequence[str]) -> bool:
    return any(cue in text_lower for cue in cues)


# --------------------------------------------------------------- cleaning ---
def clean_transcript(segments: Sequence) -> CleanedTranscript:
    """Clean ASR segments into timestamped sentences. Conservative by design:

    * whitespace normalized, obvious ASR stutters (immediately repeated words
      or 2-4 word phrases) collapsed — counted in ``stats``;
    * sentences split on existing end punctuation only (never rewritten);
    * Latin-script sentences get an initial capital (punctuation hygiene);
    * Persian text, ZWNJ (می‌رویم), numbers, equations and technical terms
      are preserved verbatim;
    * sentences that look incomplete (no end punctuation while speech
      continues) are flagged ``uncertain`` — kept, marked, never deleted;
    * paragraph starts follow gaps longer than ``config.PARAGRAPH_GAP_S``.
    """
    from . import config  # local import: keeps this module dependency-light

    para_gap = float(getattr(config, "PARAGRAPH_GAP_S", 1.5))
    sentences: list[Sentence] = []
    repetitions_removed = 0
    uncertain_count = 0
    prev_end: Optional[float] = None

    for seg_index, seg in enumerate(segments or []):
        raw = (seg.text or "").strip()
        if not raw:
            continue
        text = _WS_RE.sub(" ", raw).strip()
        text, n_rep = _collapse_repetitions(text)
        repetitions_removed += n_rep
        for a, b in _PUNCT_COLLAPSE:
            text = text.replace(a, b)
        start, end = float(seg.start), float(seg.end)

        parts = [p.strip() for p in _SENT_SPLIT_RE.split(text) if p.strip()]
        if not parts:
            parts = [text]
        for part in parts:
            para_start = (not sentences) or (
                prev_end is not None and start - prev_end > para_gap
            )
            uncertain = _looks_incomplete(part)
            sentences.append(
                Sentence(text=_capitalise_latin(part), start=start, end=end,
                         seg=seg_index, uncertain=uncertain, para_start=para_start)
            )
            uncertain_count += 1 if uncertain else 0
            prev_end = end

    # Second pass: a sentence without end punctuation that is directly
    # followed (short gap) by more speech is likely mid-sentence — flag it.
    for i, s in enumerate(sentences[:-1]):
        nxt = sentences[i + 1]
        if (not _ends_with_punctuation(s.text) and nxt.start - s.end < para_gap):
            if not s.uncertain:
                s.uncertain = True
                uncertain_count += 1

    paragraphs = sum(1 for s in sentences if s.para_start)
    stats = {
        "segments": len(list(segments or [])),
        "sentences": len(sentences),
        "paragraphs": paragraphs,
        "repetitions_removed": repetitions_removed,
        "uncertain_sentences": uncertain_count,
    }
    return CleanedTranscript(sentences=sentences, stats=stats)


def _collapse_repetitions(text: str) -> tuple[str, int]:
    """Collapse immediately repeated words/short phrases (ASR stutters)."""
    removed = 0
    if len(text) > 1500:  # keep regex cost bounded on pathological input
        return text, removed
    # single-word stutters: "که که" / "the the"
    pattern1 = re.compile(r"\b(\w+)\s+\1\b", re.UNICODE)
    for _ in range(3):
        new_text, n = pattern1.subn(r"\1", text)
        removed += n
        if n == 0:
            break
        text = new_text
    # short phrase stutters (2-4 words): "of of" already covered; "در مورد در مورد"
    pattern2 = re.compile(r"\b((?:\w+\s+){1,3}\w+)\s+\1\b", re.UNICODE)
    for _ in range(3):
        new_text, n = pattern2.subn(r"\1", text)
        removed += n
        if n == 0:
            break
        text = new_text
    return text, removed


def _ends_with_punctuation(text: str) -> bool:
    stripped = (text or "").rstrip()
    return bool(stripped) and stripped[-1] in ".؟!?…"


def _looks_incomplete(part: str) -> bool:
    """Heuristic flag for sentences that appear cut off (never rewritten)."""
    if _ends_with_punctuation(part):
        return False
    tokens = _tokens(part)
    if not tokens:
        return True
    # Starts with a question word but has no question mark: probably a question.
    if _contains_cue(part[:24].lower(), ("آیا", "چرا", "چطور", "چگونه", "کجا",
                                         "کی", "چه", "کدام", "why", "how",
                                         "what", "when", "where", "which", "who")):
        return True
    # Long fragment without any punctuation likely spans a mid-sentence cut.
    return len(part) > 240


def _capitalise_latin(text: str) -> str:
    """Capitalize the first letter of Latin-script sentences (hygiene only)."""
    if not text:
        return text
    first = text.lstrip()[:1]
    if first.isalpha() and first.isascii() and first.islower():
        latin = len(_LATIN_RANGE_RE.findall(text))
        arabic = len(_ARABIC_RANGE_RE.findall(text))
        if latin > arabic:
            return first.upper() + text.lstrip()[1:]
    return text


# ----------------------------------------------------------- segmentation ---
def segment_sections(cleaned: CleanedTranscript) -> list[Section]:
    """Split cleaned sentences into topics (and subtopics where useful).

    Boundaries come from long silences and discourse cues; oversized spans
    are split at their best internal boundary; tiny spans are merged so the
    result is a readable hierarchy, not confetti.
    """
    sentences = cleaned.sentences
    if not sentences:
        return []
    boundaries: list[int] = []
    for i in range(len(sentences) - 1):
        if _is_boundary(sentences[i], sentences[i + 1]):
            boundaries.append(i)
    spans = _split_at(sentences, boundaries)
    spans = _merge_tiny(spans)
    spans = _enforce_max(spans)

    sections: list[Section] = []
    for n, span in enumerate(spans, 1):
        key = f"topic_{n:03d}"
        subs = _subtopic_spans(span)
        title = _title_for(span)
        if len(subs) >= 2:
            sub_sections = []
            for m, sub in enumerate(subs, 1):
                sub_sections.append(Section(
                    key=f"{key}_s{m}", title=_title_for(sub),
                    start=sub[0].start, end=sub[-1].end, sentences=list(sub),
                    level="subtopic", parent=key,
                ))
            sections.append(Section(
                key=key, title=title, start=span[0].start, end=span[-1].end,
                sentences=[], level="topic", parent=None,
            ))
            sections.extend(sub_sections)
        else:
            sections.append(Section(
                key=key, title=title, start=span[0].start, end=span[-1].end,
                sentences=list(span), level="topic", parent=None,
            ))
    return sections


def _is_boundary(a: Sentence, b: Sentence) -> bool:
    gap = b.start - a.end
    head = (b.text or "")[:60].lower()
    if _contains_cue(head, STRONG_TOPIC_CUES):
        return True
    if gap >= TOPIC_GAP_S:
        return True
    if gap >= WEAK_GAP_S and _contains_cue(head, WEAK_TOPIC_CUES):
        return True
    return False


def _split_at(sentences: list[Sentence], boundaries: list[int]) -> list[list[Sentence]]:
    spans: list[list[Sentence]] = []
    start = 0
    for b in boundaries + [len(sentences) - 1]:
        spans.append(sentences[start:b + 1])
        start = b + 1
    return [s for s in spans if s]


def _enforce_max(spans: list[list[Sentence]]) -> list[list[Sentence]]:
    """Recursively split any span longer than MAX_TOPIC_S.

    Cuts are balanced (nearest the middle on ties) so uniform lectures
    produce evenly sized topics instead of one huge span plus fragments.
    """
    out: list[list[Sentence]] = []

    def _split(span: list[Sentence]) -> None:
        if len(span) > 1 and (span[-1].end - span[0].start) > MAX_TOPIC_S:
            cut = _best_internal_cut(span)
            if cut:
                _split(span[:cut])
                _split(span[cut:])
                return
        out.append(span)

    for span in spans:
        if span:
            _split(span)
    return out


def _best_internal_cut(span: list[Sentence]) -> Optional[int]:
    """Index of the strongest internal boundary within an oversized span.

    Ties are broken toward the middle of the span, which keeps recursive
    splitting balanced even when every gap looks identical.
    """
    mid = len(span) / 2.0
    best: Optional[tuple[float, float, int]] = None
    for i in range(len(span) - 1):
        a, b = span[i], span[i + 1]
        gap = max(0.0, b.start - a.end)
        score = gap
        head = (b.text or "")[:60].lower()
        if _contains_cue(head, STRONG_TOPIC_CUES):
            score += 1000
        elif _contains_cue(head, WEAK_TOPIC_CUES):
            score += 100
        if score <= 0:
            continue
        candidate = (score, -abs((i + 1) - mid), i + 1)
        if best is None or candidate > best:
            best = candidate
    return best[2] if best else None


def _is_tiny(span: list[Sentence]) -> bool:
    """A span too small to stand alone (fragment, not a real section)."""
    dur = span[-1].end - span[0].start
    return len(span) < MIN_TOPIC_SENTENCES or (dur < TINY_TOPIC_S and len(span) < 5)


def _merge_tiny(spans: list[list[Sentence]]) -> list[list[Sentence]]:
    """Merge tiny spans into the neighbour with the smaller adjacent gap."""
    spans = [list(s) for s in spans if s]
    guard = 0
    while len(spans) > 1 and guard < 100:
        guard += 1
        idx = None
        for i, span in enumerate(spans):
            if _is_tiny(span):
                idx = i
                break
        if idx is None:
            break
        if idx == 0:
            spans[1] = spans[0] + spans[1]
            del spans[0]
        elif idx == len(spans) - 1:
            spans[-2] = spans[-2] + spans[-1]
            del spans[-1]
        else:
            left_gap = spans[idx][0].start - spans[idx - 1][-1].end
            right_gap = spans[idx + 1][0].start - spans[idx][-1].end
            if left_gap <= right_gap:
                spans[idx - 1] = spans[idx - 1] + spans[idx]
                del spans[idx]
            else:
                spans[idx] = spans[idx] + spans[idx + 1]
                del spans[idx + 1]
    return [s for s in spans if s]


def _subtopic_spans(span: list[Sentence]) -> list[list[Sentence]]:
    """Split an oversized topic at weaker internal cues; flat otherwise.

    Subtopic criteria are deliberately WEAKER than outer topic boundaries
    (a bare discourse cue, or a moderate silence, is enough here) so one
    long topic can still contain navigable sub-parts while whole-lecture
    segmentation stays conservative.
    """
    dur = span[-1].end - span[0].start
    if dur <= MAX_SUBTOPIC_S and len(span) <= MAX_SUBTOPIC_SENTENCES:
        return [span]
    cuts: list[int] = []
    for i in range(1, len(span)):
        a, b = span[i - 1], span[i]
        gap = max(0.0, b.start - a.end)
        head = (b.text or "")[:60].lower()
        if _contains_cue(head, STRONG_TOPIC_CUES) or _contains_cue(head, WEAK_TOPIC_CUES) \
                or gap >= 3.0:
            cuts.append(i)
    if not cuts:
        return [span]
    subs: list[list[Sentence]] = []
    start = 0
    for c in cuts + [len(span)]:
        piece = span[start:c]
        if piece:
            subs.append(piece)
        start = c
    # merge tiny subtopics back
    merged: list[list[Sentence]] = []
    for piece in subs:
        tiny = (len(piece) < MIN_SUBTOPIC_SENTENCES
                or (piece[-1].end - piece[0].start < TINY_SUBTOPIC_S and len(piece) < 3))
        if merged and tiny:
            merged[-1] = merged[-1] + piece
        else:
            merged.append(list(piece))
    if len(merged) < 2:
        return [span]
    return merged


def _title_for(sentences: list[Sentence]) -> str:
    """Salient-phrase title: frequent content bigrams, else unigrams.

    Bigrams are counted per sentence so titles never straddle sentence
    boundaries (which would invent fake phrases).
    """
    text = " ".join(s.text for s in sentences)
    tokens = _content_tokens(text)
    if not tokens:
        words = text.split()[:6]
        return " ".join(words) + ("…" if len(text.split()) > 6 else "")
    bigrams: dict[str, int] = {}
    for s in sentences:
        stoks = _content_tokens(s.text)
        for a, b in zip(stoks, stoks[1:]):
            bigrams[f"{a} {b}"] = bigrams.get(f"{a} {b}", 0) + 1
    unigrams: dict[str, int] = {}
    for t in tokens:
        if t not in STOPWORDS:
            unigrams[t] = unigrams.get(t, 0) + 1
    if bigrams:
        best = max(bigrams.items(), key=lambda kv: (kv[1], len(kv[0].split())))[0]
        return _pretty_title(best)
    if unigrams:
        best = max(unigrams.items(), key=lambda kv: (kv[1], len(kv[0])))[0]
        return _pretty_title(best)
    return _pretty_title(" ".join(tokens[:4]))


def _pretty_title(title: str) -> str:
    title = title.strip(" .،,؛;::-")
    if not title:
        return "…"
    if len(title) > 70:
        title = title[:67].rstrip() + "…"
    # capitalize Latin titles only (Persian has no case)
    if _LATIN_RANGE_RE.search(title[:2]) and title[:1].isalpha() and title[:1].isascii():
        title = title[0].upper() + title[1:]
    return title


# ------------------------------------------------------- content extraction --
@dataclass
class Item:
    text: str
    at: Optional[float] = None
    seg: Optional[int] = None
    uncertain: bool = False
    type: str = ""
    supplementary: bool = False

    def as_dict(self) -> dict:
        d = {"text": self.text, "at": self.at, "seg": self.seg}
        if self.uncertain:
            d["uncertain"] = True
        if self.type:
            d["type"] = self.type
        if self.supplementary:
            d["supplementary"] = True
        return d


def _is_formula_sentence(sentence: Sentence) -> bool:
    low = sentence.text.lower()
    if _contains_cue(low, FORMULA_CUES):
        return True
    return bool(_FORMULA_SHAPE_RE.search(sentence.text)) or bool(_MATH_SYMBOLS_RE.search(sentence.text))


def extract_section_content(section: Section) -> dict:
    """Grounded, cue-based extraction for one section (leaf)."""
    definitions: list[Item] = []
    examples: list[Item] = []
    formulas: list[Item] = []
    notes: list[Item] = []          # important_notes (typed)
    used: set[int] = set()          # sentence indices already bucketed

    for idx, s in enumerate(section.sentences):
        low = s.text.lower()
        if _is_formula_sentence(s):
            formulas.append(Item(s.text, s.start, s.seg, s.uncertain))
            used.add(idx)
        elif _contains_cue(low, DEF_CUES):
            definitions.append(Item(s.text, s.start, s.seg, s.uncertain))
            used.add(idx)
        elif _contains_cue(low, EXAMPLE_CUES):
            examples.append(Item(s.text, s.start, s.seg, s.uncertain))
            used.add(idx)
        else:
            if _contains_cue(low, EXAM_CUES):
                notes.append(Item(s.text, s.start, s.seg, s.uncertain, type="exam-relevant"))
                used.add(idx)
            elif _contains_cue(low, WARNING_CUES):
                note_type = "distinction" if ("تفاوت" in low or "difference" in low
                                              or "distinguish" in low) else "warning"
                notes.append(Item(s.text, s.start, s.seg, s.uncertain, type=note_type))
                used.add(idx)
            elif _contains_cue(low, EMPHASIS_CUES):
                notes.append(Item(s.text, s.start, s.seg, s.uncertain, type="emphasis"))
                used.add(idx)

    key_points = _key_points(section, used)
    return {
        "definitions": definitions[:6],
        "examples": examples[:5],
        "formulas": formulas[:5],
        "important_notes": notes[:6],
        "key_points": key_points[:4],
    }


def lecture_keywords(cleaned: CleanedTranscript, top: int = 25) -> dict[str, int]:
    freq: dict[str, int] = {}
    for s in cleaned.sentences:
        for t in _content_tokens(s.text):
            freq[t] = freq.get(t, 0) + 1
    ranked = sorted(freq.items(), key=lambda kv: (-kv[1], kv[0]))
    return dict(ranked[:top])


def _key_points(section: Section, used: set[int], keywords: Optional[dict] = None) -> list[Item]:
    """Highest-information sentences not already bucketed (extractive)."""
    if keywords is None:
        keywords = {}
    scored = []
    for idx, s in enumerate(section.sentences):
        if idx in used:
            continue
        toks = _content_tokens(s.text)
        if not toks:
            continue
        score = sum(keywords.get(t, 0) for t in toks) / (1.0 + 0.4 * len(toks))
        scored.append((score, idx, s))
    scored.sort(key=lambda t: (-t[0], t[1]))
    return [Item(s.text, s.start, s.seg, s.uncertain) for _, _, s in scored]


def _section_prose(section: Section) -> str:
    """The section's cleaned text, paragraphed — the grounded 'explanation'."""
    paragraphs: list[str] = []
    cur: list[str] = []
    for s in section.sentences:
        if s.para_start and cur:
            paragraphs.append(" ".join(cur))
            cur = []
        cur.append(s.text)
    if cur:
        paragraphs.append(" ".join(cur))
    return "\n\n".join(paragraphs)


# ------------------------------------------------------- basic notes build ---
def build_basic_notes(cleaned: CleanedTranscript, sections: list[Section],
                      *, lecture: dict, language: str = "") -> dict:
    """Assemble the full schema-1.0 notes object from deterministic analysis.

    Every piece of content is extracted from the transcript itself: nothing
    is invented, and the full cleaned prose of each section is preserved in
    ``explanation`` so no information is silently dropped.
    """
    language = language or detect_language(" ".join(s.text for s in cleaned.sentences[:200]))
    keywords = lecture_keywords(cleaned)
    topic_sections = [s for s in sections if s.level == "topic"]

    topics_json: list[dict] = []
    for topic in topic_sections:
        children = [s for s in sections if s.parent == topic.key]
        if children:
            child_sentences = [s for child in children for s in child.sentences]
            entry = {
                "id": topic.key, "title": topic.title,
                "start_timestamp": round(topic.start, 2),
                "end_timestamp": round(topic.end, 2),
                "explanation": "",
                "definitions": [], "key_points": [], "examples": [],
                "formulas": [], "important_notes": [],
                "source_segments": _segment_refs(child_sentences),
                "subtopics": [_leaf_json(child, keywords, language) for child in children],
            }
        else:
            entry = _leaf_json(topic, keywords, language)
        topics_json.append(entry)

    notes = {
        "schema_version": SCHEMA_VERSION,
        "lecture": {
            "title": lecture.get("title") or "Lecture",
            "course": lecture.get("course") or "",
            "session_number": lecture.get("session_number"),
            "duration_seconds": lecture.get("duration_seconds"),
            "language": language,
            "created_at": lecture.get("created_at") or datetime.now().isoformat(timespec="seconds"),
        },
        "generator": {
            "mode": "basic",
            "generated_at": datetime.now().isoformat(timespec="seconds"),
            "llm": None,
        },
        "cleaning": cleaned.stats,
        "introduction": _basic_introduction(topic_sections, lecture, language),
        "learning_objectives": _basic_objectives(topics_json, language),
        "topics": topics_json,
        "summary": _basic_summary(cleaned, keywords, language),
        "review_questions": _basic_questions(topics_json, language),
        "source_metadata": {
            "transcript_id": lecture.get("transcript_id") or "",
            "asr_model": lecture.get("asr_model") or "",
            "timestamps_available": bool(cleaned.sentences),
        },
    }
    return notes


def _leaf_json(section: Section, keywords: dict, language: str) -> dict:
    content = extract_section_content(section)
    return {
        "id": section.key,
        "title": section.title,
        "start_timestamp": round(section.start, 2),
        "end_timestamp": round(section.end, 2),
        "explanation": _section_prose(section),
        "definitions": [i.as_dict() for i in content["definitions"]],
        "key_points": [i.as_dict() for i in content["key_points"]],
        "examples": [i.as_dict() for i in content["examples"]],
        "formulas": [i.as_dict() for i in content["formulas"]],
        "important_notes": [i.as_dict() for i in content["important_notes"]],
        "source_segments": _segment_refs(section.sentences),
    }


def _segment_refs(sentences: Sequence[Sentence], max_items: int = 400) -> list[dict]:
    refs: list[dict] = []
    seen: set[int] = set()
    for s in sentences:
        if s.seg in seen:
            continue
        seen.add(s.seg)
        refs.append({
            "index": s.seg,
            "start": round(s.start, 2),
            "end": round(s.end, 2),
            "excerpt": s.text[:80],
        })
        if len(refs) >= max_items:
            break
    return refs


def _basic_introduction(topics: list[Section], lecture: dict, language: str) -> str:
    if not topics:
        return ""
    titles = "، ".join(f"«{t.title}»" if language == "fa" else f"'{t.title}'"
                       for t in topics[:8])
    dur = lecture.get("duration_seconds")
    dur_text = format_ts(dur) if dur else ""
    if language == "fa":
        intro = f"این جلسه ({dur_text}) {len(topics)} موضوع اصلی دارد: {titles}."
    else:
        intro = f"This lecture ({dur_text}) covers {len(topics)} main topics: {titles}."
    first = topics[0].sentences[0].text if topics[0].sentences else ""
    if first:
        intro += " " + (first[:220] + ("…" if len(first) > 220 else ""))
    return intro


def _basic_objectives(topics: list[dict], language: str) -> list[str]:
    objectives: list[str] = []
    for topic in topics[:8]:
        if language == "fa":
            objectives.append(f"مفهوم «{topic['title']}» را توضیح دهید.")
        else:
            objectives.append(f"Explain the concept of '{topic['title']}'.")
    n_defs = sum(len(t.get("definitions") or []) for t in topics)
    n_defs += sum(len(st.get("definitions") or []) for t in topics for st in t.get("subtopics") or [])
    if n_defs >= 2:
        objectives.append(
            "تعریف‌های کلیدی ارائه‌شده در جلسه را به‌درستی بیان کنید." if language == "fa"
            else "State the key definitions presented in the lecture correctly."
        )
    return objectives


def _basic_summary(cleaned: CleanedTranscript, keywords: dict, language: str) -> str:
    sentences = cleaned.sentences
    if not sentences:
        return ""
    bins = max(1, min(6, len(sentences) // 4))
    chosen: list[Sentence] = []
    bin_size = len(sentences) / bins
    for b in range(bins):
        lo, hi = int(b * bin_size), int((b + 1) * bin_size)
        window = sentences[lo:hi]
        if not window:
            continue
        best = max(
            window,
            key=lambda s: sum(keywords.get(t, 0) for t in _content_tokens(s.text))
            / (1.0 + 0.4 * len(_content_tokens(s.text))),
        )
        toks = _content_tokens(best.text)
        if toks and sum(keywords.get(t, 0) for t in toks) >= 2:
            chosen.append(best)
    if not chosen:
        chosen = sentences[:3]
    chosen.sort(key=lambda s: (s.start, s.seg))
    text = " ".join(s.text for s in chosen)
    if len(text) > 900:
        text = text[:897].rstrip() + "…"
    return text


def _basic_questions(topics: list[dict], language: str) -> list[dict]:
    questions: list[dict] = []

    def _ref(text: str, words: int = 10) -> str:
        parts = text.split()
        ref = " ".join(parts[:words])
        return ref + ("…" if len(parts) > words else "")

    for topic in topics:
        leaves = [topic] + (topic.get("subtopics") or [])
        for leaf in leaves:
            tid = leaf.get("id")
            for d in (leaf.get("definitions") or [])[:3]:
                text = d.get("text", "") if isinstance(d, dict) else str(d)
                questions.append({
                    "type": "definition", "topic_id": tid,
                    "question": (f"تعریف «{_ref(text, 8)}» را بنویسید و مختصر توضیح دهید."
                                 if language == "fa" else
                                 f"Define «{_ref(text, 8)}» and explain it briefly."),
                })
            for f in (leaf.get("formulas") or [])[:2]:
                text = f.get("text", "") if isinstance(f, dict) else str(f)
                questions.append({
                    "type": "problem-solving", "topic_id": tid,
                    "question": (f"فرمول «{_ref(text, 10)}» را بنویسید و معنی هر جزء را توضیح دهید."
                                 if language == "fa" else
                                 f"Write the formula «{_ref(text, 10)}» and explain each part."),
                })
            for n in (leaf.get("important_notes") or [])[:2]:
                if not isinstance(n, dict) or n.get("type") not in ("distinction", "warning"):
                    continue
                text = n.get("text", "")
                questions.append({
                    "type": "comparison", "topic_id": tid,
                    "question": (f"تفاوت/تفاوت‌هایی که در جلسه درباره‌ی «{_ref(text, 12)}» گفته شد را توضیح دهید."
                                 if language == "fa" else
                                 f"Explain the distinction made in the lecture about «{_ref(text, 12)}»."),
                })
            for k in (leaf.get("key_points") or [])[:2]:
                text = k.get("text", "") if isinstance(k, dict) else str(k)
                questions.append({
                    "type": "concept", "topic_id": tid,
                    "question": (f"به بیان خود توضیح دهید: «{_ref(text, 12)}»"
                                 if language == "fa" else
                                 f"Explain in your own words: «{_ref(text, 12)}»"),
                })
    # de-duplicate by question text, cap the list
    seen: set[str] = set()
    unique: list[dict] = []
    for q in questions:
        if q["question"] in seen:
            continue
        seen.add(q["question"])
        unique.append(q)
    return unique[:14]


# ------------------------------------------------------ schema validation ----
def validate_notes(data) -> list[str]:
    """Return a list of structural problems (empty list = valid).

    Deliberately tolerant: missing optional fields are fine (normalize_notes
    fills them); only structural corruption is reported.
    """
    problems: list[str] = []
    if not isinstance(data, dict):
        return ["notes must be a JSON object"]
    if not isinstance(data.get("schema_version"), str):
        problems.append("schema_version must be a string")
    lecture = data.get("lecture")
    if not isinstance(lecture, dict):
        problems.append("lecture must be an object")
    else:
        if not isinstance(lecture.get("title", ""), str):
            problems.append("lecture.title must be a string")
        for key in ("duration_seconds", "session_number"):
            if key in lecture and lecture[key] is not None and not isinstance(lecture[key], (int, float)):
                problems.append(f"lecture.{key} must be a number or null")
    topics = data.get("topics")
    if not isinstance(topics, list):
        problems.append("topics must be a list")
    else:
        ids: set[str] = set()
        for i, topic in enumerate(topics):
            if not isinstance(topic, dict):
                problems.append(f"topics[{i}] must be an object")
                continue
            tid = topic.get("id")
            if not isinstance(tid, str) or not tid:
                problems.append(f"topics[{i}].id must be a non-empty string")
            elif tid in ids:
                problems.append(f"duplicate topic id '{tid}'")
            else:
                ids.add(tid)
            if not isinstance(topic.get("title", ""), str):
                problems.append(f"topics[{i}].title must be a string")
            for ts in ("start_timestamp", "end_timestamp"):
                if ts in topic and topic[ts] is not None and not isinstance(topic[ts], (int, float)):
                    problems.append(f"topics[{i}].{ts} must be a number or null")
            for lst in ("definitions", "key_points", "examples", "formulas",
                        "important_notes", "source_segments"):
                if lst in topic and not isinstance(topic[lst], list):
                    problems.append(f"topics[{i}].{lst} must be a list")
            for sub in topic.get("subtopics") or []:
                if not isinstance(sub, dict) or not isinstance(sub.get("id"), str):
                    problems.append(f"topics[{i}].subtopics must contain objects with string ids")
    for lst in ("learning_objectives", "review_questions"):
        if lst in data and not isinstance(data[lst], list):
            problems.append(f"{lst} must be a list")
    if "summary" in data and not isinstance(data.get("summary"), str):
        problems.append("summary must be a string")
    if "source_metadata" in data and not isinstance(data.get("source_metadata"), dict):
        problems.append("source_metadata must be an object")
    return problems[:12]


def normalize_notes(data: dict) -> dict:
    """Fill missing optional fields and coerce loose items into the schema.

    Used when loading generated OR user-edited notes, so a slightly malformed
    hand-edit degrades gracefully instead of breaking the exports.
    """
    if not isinstance(data, dict):
        data = {}
    data = dict(data)
    data.setdefault("schema_version", SCHEMA_VERSION)

    lecture = data.get("lecture")
    if not isinstance(lecture, dict):
        lecture = {}
    lecture.setdefault("title", "Lecture")
    lecture.setdefault("course", "")
    lecture.setdefault("session_number", None)
    lecture.setdefault("duration_seconds", None)
    lecture.setdefault("language", detect_language(str(lecture.get("title", ""))))
    lecture.setdefault("created_at", datetime.now().isoformat(timespec="seconds"))
    data["lecture"] = lecture

    if not isinstance(data.get("generator"), dict):
        data["generator"] = {"mode": "basic", "generated_at": lecture["created_at"], "llm": None}
    if not isinstance(data.get("cleaning"), dict):
        data["cleaning"] = {}
    if not isinstance(data.get("introduction"), str):
        data["introduction"] = ""
    if not isinstance(data.get("summary"), str):
        data["summary"] = ""
    if not isinstance(data.get("learning_objectives"), list):
        data["learning_objectives"] = []
    else:
        data["learning_objectives"] = [
            o if isinstance(o, str) else str(o) for o in data["learning_objectives"]
        ]

    def _norm_items(value, with_type: bool = False) -> list[dict]:
        out: list[dict] = []
        if not isinstance(value, list):
            return out
        for item in value:
            if isinstance(item, str):
                item = {"text": item, "at": None}
            if not isinstance(item, dict):
                continue
            text = item.get("text")
            if not isinstance(text, str) or not text.strip():
                continue
            norm = {"text": text, "at": item.get("at") if isinstance(item.get("at"), (int, float)) else None}
            if with_type and isinstance(item.get("type"), str):
                norm["type"] = item["type"]
            if isinstance(item.get("uncertain"), bool):
                norm["uncertain"] = item["uncertain"]
            if isinstance(item.get("supplementary"), bool):
                norm["supplementary"] = item["supplementary"]
            out.append(norm)
        return out

    topics = data.get("topics")
    if not isinstance(topics, list):
        topics = []
    norm_topics: list[dict] = []
    for i, topic in enumerate(topics):
        if not isinstance(topic, dict):
            continue
        entry = dict(topic)
        entry.setdefault("id", f"topic_{i + 1:03d}")
        entry.setdefault("title", "")
        for ts in ("start_timestamp", "end_timestamp"):
            entry[ts] = entry.get(ts) if isinstance(entry.get(ts), (int, float)) else None
        entry["explanation"] = entry.get("explanation") if isinstance(entry.get("explanation"), str) else ""
        entry["definitions"] = _norm_items(entry.get("definitions"))
        entry["key_points"] = _norm_items(entry.get("key_points"))
        entry["examples"] = _norm_items(entry.get("examples"))
        entry["formulas"] = _norm_items(entry.get("formulas"))
        entry["important_notes"] = _norm_items(entry.get("important_notes"), with_type=True)
        entry["source_segments"] = [
            r for r in (entry.get("source_segments") or [])
            if isinstance(r, dict) and isinstance(r.get("index"), int)
        ] if isinstance(entry.get("source_segments"), list) else []
        subs = []
        for sub in entry.get("subtopics") or []:
            if isinstance(sub, dict):
                s = dict(sub)
                s.setdefault("id", f"{entry['id']}_s1")
                s.setdefault("title", "")
                s["explanation"] = s.get("explanation") if isinstance(s.get("explanation"), str) else ""
                for lst in ("definitions", "key_points", "examples", "formulas"):
                    s[lst] = _norm_items(s.get(lst))
                s["important_notes"] = _norm_items(s.get("important_notes"), with_type=True)
                s["source_segments"] = [
                    r for r in (s.get("source_segments") or [])
                    if isinstance(r, dict) and isinstance(r.get("index"), int)
                ] if isinstance(s.get("source_segments"), list) else []
                subs.append(s)
        entry["subtopics"] = subs
        norm_topics.append(entry)
    data["topics"] = norm_topics

    questions = []
    for q in data.get("review_questions") or []:
        if isinstance(q, str):
            questions.append({"type": "concept", "question": q})
        elif isinstance(q, dict) and isinstance(q.get("question"), str):
            questions.append({
                "type": q.get("type") if isinstance(q.get("type"), str) else "concept",
                "question": q["question"],
                "topic_id": q.get("topic_id") if isinstance(q.get("topic_id"), str) else None,
            })
    data["review_questions"] = questions

    if not isinstance(data.get("source_metadata"), dict):
        data["source_metadata"] = {}
    data["source_metadata"].setdefault("transcript_id", "")
    data["source_metadata"].setdefault("asr_model", "")
    data["source_metadata"].setdefault("timestamps_available", bool(norm_topics))
    return data


# --------------------------------------------------------------- renderers ---
def _item_text(item: dict, language: str) -> str:
    text = item.get("text", "") if isinstance(item, dict) else str(item)
    suffix = ""
    if isinstance(item, dict):
        if item.get("supplementary"):
            suffix = f"  [{SUPPLEMENTARY_LABEL}]"
        elif item.get("uncertain"):
            suffix = "  (— نامشخص در ضبط منبع)" if language == "fa" else "  (unclear in the source recording)"
    at = item.get("at") if isinstance(item, dict) else None
    ts = f" [{format_ts(at)}]" if at is not None else ""
    return f"{text}{ts}{suffix}"


def render_markdown(notes: dict, language: Optional[str] = None) -> str:
    """Primary portable notes format (Markdown, LaTeX-compatible formulas)."""
    notes = normalize_notes(notes)
    language = language or notes["lecture"].get("language") or "en"
    fa = language == "fa"
    L = notes["lecture"]
    out: list[str] = []

    out.append(f"# {L['title']}")
    meta = []
    if L.get("course"):
        meta.append(f"**{'درس' if fa else 'Course'}:** {L['course']}")
    if L.get("session_number"):
        meta.append(f"**{'جلسه' if fa else 'Session'}:** {L['session_number']}")
    if L.get("duration_seconds"):
        meta.append(f"**{'مدت' if fa else 'Duration'}:** {format_ts(L['duration_seconds'])}")
    meta.append(f"**{'تاریخ تولید' if fa else 'Generated'}:** {L['created_at']}")
    out.append(" · ".join(meta))
    out.append("")

    if notes.get("introduction"):
        out.append(f"## {'مقدمه' if fa else 'Introduction'}")
        out.append("")
        out.append(notes["introduction"])
        out.append("")

    if notes.get("learning_objectives"):
        out.append(f"## {'اهداف یادگیری' if fa else 'Learning objectives'}")
        out.append("")
        out.extend(f"- {o}" for o in notes["learning_objectives"])
        out.append("")

    out.append(f"## {'سرفصل‌های اصلی' if fa else 'Main topics'}")
    out.append("")
    for topic in notes["topics"]:
        rng = _topic_range(topic)
        out.append(f"### {topic['title']}" + (f"  ·  `{rng}`" if rng else ""))
        out.append("")
        if topic.get("explanation"):
            out.append(topic["explanation"])
            out.append("")
        out.extend(_render_buckets(topic, fa))
        for sub in topic.get("subtopics") or []:
            srng = _topic_range(sub)
            out.append(f"#### {sub['title']}" + (f"  ·  `{srng}`" if srng else ""))
            out.append("")
            if sub.get("explanation"):
                out.append(sub["explanation"])
                out.append("")
            out.extend(_render_buckets(sub, fa))
        out.append("")

    if notes.get("summary"):
        out.append(f"## {'خلاصه' if fa else 'Summary'}")
        out.append("")
        out.append(notes["summary"])
        out.append("")

    if notes.get("review_questions"):
        out.append(f"## {'پرسش‌های مرور' if fa else 'Review questions'}")
        out.append("")
        for i, q in enumerate(notes["review_questions"], 1):
            out.append(f"{i}. **[{q.get('type', 'concept')}]** {q['question']}")
        out.append("")

    refs = _source_references(notes)
    if refs:
        out.append(f"## {'ارجاعات منبع' if fa else 'Source references'}")
        out.append("")
        out.extend(refs)
        out.append("")

    gen = notes.get("generator") or {}
    mode = "LLM-enhanced" if gen.get("mode") == "llm-enhanced" else "Basic (deterministic)"
    out.append("---")
    out.append(
        f"*Generated by Nemo-Note study notes — {mode} mode, schema {notes.get('schema_version')}. "
        + ("همه‌ی محتوا از رونوشت همین جلسه استخراج شده است؛ محتوای الحاقی فقط با برچسب "
           + SUPPLEMENTARY_LABEL + " مشخص می‌شود."
           if fa else
           "All content is extracted from this lecture's transcript; supplementary items carry the exact label "
           + SUPPLEMENTARY_LABEL + ".")
        + "*"
    )
    return "\n".join(out).rstrip() + "\n"


def _topic_range(topic: dict) -> str:
    start, end = topic.get("start_timestamp"), topic.get("end_timestamp")
    if start is None:
        return ""
    return f"{format_ts(start)} – {format_ts(end) if end is not None else '?'}"


def _render_buckets(leaf: dict, fa: bool) -> list[str]:
    out: list[str] = []
    sections = (
        ("definitions", "تعاریف" if fa else "Definitions"),
        ("key_points", "سرنخ‌های کلیدی" if fa else "Key points"),
        ("examples", "مثال‌های استاد" if fa else "Examples from the lecture"),
        ("formulas", "فرمول‌ها و روابط" if fa else "Formulas & equations"),
        ("important_notes", "یادداشت‌های مهم" if fa else "Important notes"),
    )
    for key, label in sections:
        items = leaf.get(key) or []
        if not items:
            continue
        out.append(f"**{label}**")
        out.append("")
        for item in items:
            if key == "important_notes" and isinstance(item, dict) and item.get("type"):
                tag = {"emphasis": "تأکید" if fa else "emphasis",
                       "exam-relevant": "مرتبط با امتحان" if fa else "exam-relevant",
                       "warning": "هشدار" if fa else "warning",
                       "distinction": "تمایز" if fa else "distinction"}.get(item["type"], item["type"])
                out.append(f"- **[{tag}]** {_item_text(item, 'fa' if fa else 'en')}")
            elif key == "formulas":
                text = item.get("text", "") if isinstance(item, dict) else str(item)
                at = item.get("at") if isinstance(item, dict) else None
                ts = f"  [{format_ts(at)}]" if at is not None else ""
                out.append(f"- `{text}`{ts}")
            else:
                out.append(f"- {_item_text(item, 'fa' if fa else 'en')}")
        out.append("")
    return out


def _source_references(notes: dict) -> list[str]:
    refs: list[str] = []
    for topic in notes["topics"]:
        segs = topic.get("source_segments") or []
        rng = _topic_range(topic)
        if segs and rng:
            refs.append(f"- `{topic['id']}` {topic['title']} — {rng} "
                        f"(segments {segs[0]['index']}–{segs[-1]['index']})")
        elif rng:
            refs.append(f"- `{topic['id']}` {topic['title']} — {rng}")
    meta = notes.get("source_metadata") or {}
    if meta.get("transcript_id"):
        refs.append(f"- transcript id: `{meta['transcript_id']}`"
                    + (f" (ASR: {meta['asr_model']})" if meta.get("asr_model") else ""))
    return refs


def render_html(notes: dict, language: Optional[str] = None) -> str:
    """Print-ready HTML (the zero-dependency 'PDF' path: browser → Print →
    Save as PDF). Persian/RTL and mixed text render natively in the browser.
    No external resources; safe for offline use.

    Styled for an attractive printout: a gradient cover header with meta
    chips, numbered topic cards, colour-coded item groups (definitions, key
    points, examples, formulas, important notes), timestamp pills, and print
    rules (A4, page-break control, exact colour reproduction). All colours
    are dark text on light tints, so the sheet stays readable even when the
    browser prints without background graphics.
    """
    notes = normalize_notes(notes)
    language = language or notes["lecture"].get("language") or "en"
    fa = language == "fa"
    L = notes["lecture"]
    e = html.escape
    rtl = "rtl" if fa else "ltr"

    css = """
    @page { size: A4; margin: 1.8cm 1.6cm; }
    * { box-sizing: border-box; }
    html { -webkit-print-color-adjust: exact; print-color-adjust: exact; }
    body { font-family: "Vazirmatn", "Segoe UI", Tahoma, "Noto Naskh Arabic",
           "FreeSans", sans-serif; font-size: 11pt; line-height: 1.9;
           color: #1f2937; margin: 0; background: #ffffff; }
    a { color: inherit; text-decoration: none; }

    /* ---------------- cover header ---------------- */
    .cover { border: 3px solid #4f46e5; border-radius: 14px;
             background: linear-gradient(135deg, #eef2ff 0%, #ecfdf5 100%);
             padding: 20pt 22pt 14pt; margin-bottom: 14pt; }
    .kicker { margin: 0 0 2pt; color: #4338ca; font-size: 9pt;
              font-weight: 700; letter-spacing: 1px; }
    .cover h1 { margin: 0 0 8pt; font-size: 21pt; line-height: 1.5;
                color: #1e1b4b; }
    .chips li { display: inline-block; margin: 0 0 4pt; padding: 1pt 10pt;
                background: #ffffff; border: 1px solid #c7d2fe;
                border-radius: 999px; color: #3730a3; font-size: 9pt; }
    .chips { margin: 0; padding: 0; list-style: none; }

    /* ---------------- cards & headings ---------------- */
    .card { border: 1px solid #e5e7eb; border-radius: 10px;
            padding: 10pt 14pt; margin: 0 0 12pt; background: #ffffff; }
    h2 { font-size: 14.5pt; margin: 16pt 0 8pt; color: #1e1b4b;
         border-bottom: 2px solid #e0e7ff; padding-bottom: 4pt;
         page-break-after: avoid; }
    .card h2 { margin-top: 0; }
    h3 { font-size: 12.5pt; margin: 0; color: #111827; page-break-after: avoid; }
    h4 { font-size: 11.5pt; margin: 10pt 0 4pt; color: #312e81;
         page-break-after: avoid; }
    p { margin: 0 0 7pt; }
    ul, ol { margin: 0 0 7pt; padding-inline-start: 20pt; }
    li { margin-bottom: 3pt; }

    /* ---------------- table of contents ---------------- */
    nav.toc { border: 1px solid #e5e7eb; border-inline-start: 4px solid #6366f1;
              border-radius: 10px; padding: 10pt 14pt; margin-bottom: 14pt;
              background: #fbfcff; }
    nav.toc b { color: #312e81; font-size: 11.5pt; }
    nav.toc ul { margin: 6pt 0 0; padding-inline-start: 18pt; }
    nav.toc li { margin-bottom: 2pt; }
    nav.toc a { color: #3730a3; }

    /* ---------------- topic cards ---------------- */
    section.topic { border: 1px solid #e5e7eb; border-radius: 12px;
                    padding: 12pt 16pt; margin-bottom: 12pt;
                    background: #ffffff; }
    .topic-head { display: flex; align-items: baseline; gap: 8pt;
                  border-bottom: 1px dashed #c7d2fe;
                  padding-bottom: 6pt; margin-bottom: 8pt;
                  page-break-after: avoid; }
    .topic-no { flex: none; display: inline-block; min-width: 20pt;
                text-align: center; background: #4f46e5; color: #ffffff;
                border-radius: 6px; padding: 0 5pt; font-size: 10.5pt;
                font-weight: 700; }
    .subtopic { margin: 10pt 0 2pt; padding: 8pt 12pt;
                border: 1px solid #e5e7eb; border-radius: 10px;
                background: #f8fafc; }
    .subtopic h4 { margin-top: 0; }

    /* ---------------- item groups (colour-coded) ---------------- */
    .group { margin: 8pt 0; page-break-inside: avoid; }
    .group-label { margin: 0 0 4pt; font-weight: 700; font-size: 10.5pt; }
    .group-label .gi { margin-inline-end: 4pt; }
    .g-def  .group-label { color: #1d4ed8; }
    .g-keys .group-label { color: #b45309; }
    .g-ex   .group-label { color: #0f766e; }
    .g-form .group-label { color: #6d28d9; }
    .g-imp  .group-label { color: #be123c; }
    .g-def ul  { border-inline-start: 3px solid #bfdbfe; }
    .g-keys ul { border-inline-start: 3px solid #fde68a; }
    .g-ex ul   { border-inline-start: 3px solid #99f6e4; }
    .g-imp ul  { border-inline-start: 3px solid #fecdd3; }

    /* ---------------- chips & special text ---------------- */
    .ts { color: #047857; font-size: 8.5pt; font-weight: 700;
          background: #ecfdf5; border: 1px solid #a7f3d0;
          border-radius: 999px; padding: 0 6pt; white-space: nowrap; }
    .tag { border-radius: 999px; padding: 0 7pt; font-size: 8.5pt;
           font-weight: 700; background: #eef2ff; color: #3730a3;
           border: 1px solid #e0e7ff; white-space: nowrap; }
    .tag-emphasis    { background: #eff6ff; color: #1d4ed8; border-color: #bfdbfe; }
    .tag-exam-relevant { background: #fef2f2; color: #b91c1c; border-color: #fecaca; }
    .tag-warning     { background: #fffbeb; color: #b45309; border-color: #fde68a; }
    .tag-distinction { background: #f5f3ff; color: #6d28d9; border-color: #ddd6fe; }
    .supp { color: #92400e; font-size: 9pt; font-style: italic; }
    .unclear { color: #92400e; font-size: 9pt; }

    pre.formula { background: #f5f3ff; border: 1px solid #ddd6fe;
                  border-radius: 8px; padding: 7pt 10pt; margin: 4pt 0;
                  direction: ltr; text-align: left; overflow-x: auto;
                  font-size: 10.5pt; color: #4c1d95;
                  font-family: "JetBrains Mono", "Cascadia Code", Consolas,
                             "Courier New", monospace; }

    /* ---------------- summary & questions ---------------- */
    .summary-card { background: #ecfdf5; border: 1px solid #a7f3d0;
                    border-radius: 10px; padding: 10pt 14pt; }
    .summary-card h2 { border-bottom-color: #a7f3d0; margin-top: 0; }
    .q-list { counter-reset: q; list-style: none; padding-inline-start: 0; }
    .q-list li { counter-increment: q; margin-bottom: 6pt;
                 padding: 6pt 10pt; border: 1px solid #e5e7eb;
                 border-radius: 8px; background: #fbfcff;
                 page-break-inside: avoid; }
    .q-list li::before { content: counter(q) ". "; font-weight: 700;
                         color: #4338ca; }

    .print-tip { border: 1.5px dashed #d97706; background: #fffbeb;
                 color: #92400e; border-radius: 10px; padding: 8pt 12pt;
                 margin-bottom: 12pt; font-size: 9.5pt; }

    footer { margin-top: 18pt; color: #6b7280; font-size: 8.5pt;
             border-top: 1px solid #e5e7eb; padding-top: 6pt; }
    @media print {
      nav.toc { page-break-after: always; }
      .cover { page-break-after: avoid; }
      .print-tip { display: none; }
    }
    """

    def _items_html(items: list, with_tag: bool = False) -> str:
        rows = []
        for item in items:
            if isinstance(item, str):
                item = {"text": item}
            text = e(str(item.get("text", "")))
            extra = ""
            if isinstance(item, dict):
                at = item.get("at")
                if at is not None:
                    extra += f' <span class="ts">[{format_ts(at)}]</span>'
                if item.get("supplementary"):
                    extra += f' <span class="supp">({e(SUPPLEMENTARY_LABEL)})</span>'
                elif item.get("uncertain"):
                    label = "نامشخص در ضبط" if fa else "unclear in source"
                    extra += f' <span class="unclear">({e(label)})</span>'
                if with_tag and item.get("type"):
                    qtype = e(str(item["type"]))
                    extra = f'<span class="tag tag-{qtype}">[{qtype}]</span> ' + extra
            rows.append(f"<li>{text}{extra}</li>")
        return "<ul>" + "".join(rows) + "</ul>"

    def _bucket(label: str, items: list, cls: str, icon: str,
                formulas: bool = False, tag: bool = False) -> str:
        if not items:
            return ""
        if formulas:
            lis = []
            for i in items:
                if isinstance(i, dict):
                    txt = e(str(i.get("text", "")))
                    extra = ""
                    if i.get("at") is not None:
                        extra += f' <span class="ts">[{format_ts(i["at"])}]</span>'
                    if i.get("supplementary"):
                        extra += f' <span class="supp">({e(SUPPLEMENTARY_LABEL)})</span>'
                    elif i.get("uncertain"):
                        lab = "نامشخص در ضبط" if fa else "unclear in source"
                        extra += f' <span class="unclear">({e(lab)})</span>'
                    lis.append(f'<li><pre class="formula">{txt}</pre>{extra}</li>')
                else:
                    lis.append(f'<li><pre class="formula">{e(str(i))}</pre></li>')
            return _group(cls, icon, label, "<ul>" + "".join(lis) + "</ul>")
        return _group(cls, icon, label, _items_html(items, with_tag=tag))

    def _group(cls: str, icon: str, label: str, inner: str) -> str:
        if not inner:
            return ""
        return (f'<div class="group {cls}"><p class="group-label">'
                f'<span class="gi">{icon}</span>{e(label)}</p>{inner}</div>')

    parts: list[str] = []
    parts.append(f'<!DOCTYPE html><html lang="{e(language)}" dir="{rtl}"><head>'
                 f'<meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">'
                 f"<title>{e(L['title'])}</title><style>{css}</style></head><body>")

    # Screen-only tip: the URL/date printed at the top of a saved PDF is the
    # BROWSER's print header — a print-dialog setting no web page can turn
    # off. Tell the student how to keep it out of the PDF; hidden in print.
    parts.append(
        '<div class="print-tip">'
        '<span dir="rtl">نکته‌ی چاپ: در پنجره‌ی پرینت، تیک «Headers and footers» را بردارید تا آدرس صفحه در PDF نیفتد.</span><br>'
        '<span dir="ltr">Printing tip: in the print dialog, uncheck "Headers and footers" to keep the page URL out of your PDF.</span>'
        '</div>'
    )

    # ---- cover ----
    chips = []
    if L.get("course"):
        chips.append(f"{'درس' if fa else 'Course'}: {e(str(L['course']))}")
    if L.get("session_number"):
        chips.append(f"{'جلسه' if fa else 'Session'}: {e(str(L['session_number']))}")
    if L.get("duration_seconds"):
        chips.append(f"{'مدت' if fa else 'Duration'}: {format_ts(L['duration_seconds'])}")
    if L.get("created_at"):
        chips.append(f"{'تاریخ' if fa else 'Generated'}: "
                     f"{e(str(L['created_at'])[:16].replace('T', ' '))}")
    chip_html = "".join(f"<li>{c}</li>" for c in chips)
    parts.append(
        '<div class="cover">'
        f'<p class="kicker">{"یادداشت‌های درس" if fa else "STUDY NOTES"}</p>'
        f"<h1>{e(L['title'])}</h1>"
        f'<ul class="chips">{chip_html}</ul></div>'
    )

    if notes.get("introduction"):
        parts.append(f'<section class="card"><h2 id="introduction">'
                     f'{"مقدمه" if fa else "Introduction"}</h2>'
                     f"<p>{e(notes['introduction'])}</p></section>")

    if notes.get("learning_objectives"):
        objs = "".join(f"<li>{e(o)}</li>" for o in notes["learning_objectives"])
        parts.append(f'<section class="card"><h2 id="objectives">'
                     f'{"اهداف یادگیری" if fa else "Learning objectives"}</h2>'
                     f"<ul>{objs}</ul></section>")

    if notes.get("topics"):
        toc = []
        for t in notes["topics"]:
            toc.append(f'<li><a href="#{e(t["id"])}">{e(t["title"])}</a>'
                       f' <span class="ts">[{_topic_range(t)}]</span></li>')
        parts.append(f'<nav class="toc"><b>{"سرفصل‌ها" if fa else "Contents"}</b>'
                     f"<ul>{''.join(toc)}</ul></nav>")

    parts.append(f'<h2 id="topics">{"سرفصل‌های اصلی" if fa else "Main topics"}</h2>')

    def _leaf_body(leaf: dict) -> str:
        out = []
        if leaf.get("explanation"):
            out.append(f"<p>{e(leaf['explanation'])}</p>")
        out.append(_bucket("تعاریف" if fa else "Definitions",
                           leaf.get("definitions") or [], "g-def", "📘"))
        out.append(_bucket("سرنخ‌های کلیدی" if fa else "Key points",
                           leaf.get("key_points") or [], "g-keys", "💡"))
        out.append(_bucket("مثال‌های استاد" if fa else "Examples from the lecture",
                           leaf.get("examples") or [], "g-ex", "🧪"))
        out.append(_bucket("فرمول‌ها و روابط" if fa else "Formulas & equations",
                           leaf.get("formulas") or [], "g-form", "📐",
                           formulas=True))
        out.append(_bucket("یادداشت‌های مهم" if fa else "Important notes",
                           leaf.get("important_notes") or [], "g-imp", "⭐",
                           tag=True))
        return "".join(out)

    for n, topic in enumerate(notes["topics"], 1):
        parts.append(
            f'<section class="topic" id="{e(topic["id"])}">'
            f'<div class="topic-head"><span class="topic-no">{n}</span>'
            f'<h3>{e(topic["title"])} <span class="ts">[{_topic_range(topic)}]</span></h3></div>'
            f"{_leaf_body(topic)}"
        )
        for sub in topic.get("subtopics") or []:
            parts.append(
                f'<div class="subtopic" id="{e(sub["id"])}">'
                f'<h4>{e(sub["title"])} <span class="ts">[{_topic_range(sub)}]</span></h4>'
                f"{_leaf_body(sub)}</div>"
            )
        parts.append("</section>")

    if notes.get("summary"):
        parts.append(f'<section class="card summary-card"><h2 id="summary">'
                     f'{"خلاصه" if fa else "Summary"}</h2>'
                     f"<p>{e(notes['summary'])}</p></section>")

    if notes.get("review_questions"):
        qs = []
        for q in notes["review_questions"]:
            qtype = e(str(q.get("type", "concept")))
            qs.append(f'<li><span class="tag tag-{qtype}">[{qtype}]</span> '
                      f'{e(q["question"])}</li>')
        parts.append(f'<section class="card"><h2 id="questions">'
                     f'{"پرسش‌های مرور" if fa else "Review questions"}</h2>'
                     f'<ol class="q-list">{"".join(qs)}</ol></section>')

    refs = _source_references(notes)
    if refs:
        parts.append(f'<section class="card"><h2 id="references">'
                     f'{"ارجاعات منبع" if fa else "Source references"}</h2><ul>'
                     + "".join(f"<li>{e(r.lstrip('- '))}</li>" for r in refs)
                     + "</ul></section>")

    gen = notes.get("generator") or {}
    mode = "LLM-enhanced" if gen.get("mode") == "llm-enhanced" else "Basic (deterministic)"
    parts.append(f"<footer>Generated by Nemo-Note study notes — {e(mode)}, "
                 f"schema {e(str(notes.get('schema_version', '')))}. "
                 f"{'Print (Ctrl+P) → Save as PDF; enable page numbers in the print dialog.'}</footer>")
    parts.append("</body></html>")
    return "".join(parts)


def atomic_write_text(path: "os.PathLike | str", text: str) -> None:
    """Write via a temp file in the same directory + os.replace (atomic)."""
    path = str(path)
    directory = os.path.dirname(path) or "."
    os.makedirs(directory, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=directory, prefix=".notes-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


# ------------------------------------------------------------- entry point ---
def chunk_for_llm(notes: dict, max_chars: int = 9000, overlap_sentences: int = 3) -> list[dict]:
    """Group topics into LLM-sized chunks with boundary context carry-over.

    Each chunk: {"topic_ids": [...], "context_titles": [...], "sections":
    [{"id", "title", "time_range", "text"}]} — `text` is the section's
    grounded prose, so the LLM enriches the real transcript, never void.
    """
    chunks: list[dict] = []
    current: list[dict] = []
    current_len = 0
    last_titles: list[str] = []
    for topic in notes.get("topics") or []:
        leaves = [topic] + (topic.get("subtopics") or [])
        payload_sections = []
        for leaf in leaves:
            prose = leaf.get("explanation") or ""
            if not prose:
                prose = " ".join(
                    r.get("excerpt", "") for r in (leaf.get("source_segments") or [])[:12]
                )
            payload_sections.append({
                "id": leaf.get("id", ""),
                "title": leaf.get("title", ""),
                "time_range": _topic_range(leaf),
                "text": prose[:6000],
            })
        size = sum(len(s["text"]) for s in payload_sections)
        if current and current_len + size > max_chars:
            chunks.append({
                "topic_ids": [t["topic_id"] for t in current],
                "context_titles": last_titles[-3:],
                "sections": [s for t in current for s in t["sections"]],
            })
            current, current_len = [], 0
        current.append({"topic_id": topic.get("id", ""), "sections": payload_sections})
        current_len += size
        last_titles.append(topic.get("title", ""))
    if current:
        chunks.append({
            "topic_ids": [t["topic_id"] for t in current],
            "context_titles": last_titles[-3:],
            "sections": [s for t in current for s in t["sections"]],
        })
    return chunks


def generate_notes(
    segments: Sequence,
    *,
    lecture: dict,
    language: str = "",
    llm_enrich: Optional[Callable[[dict, str], dict]] = None,
) -> dict:
    """Full notes pipeline. Raises only on structural corruption (the job
    worker turns that into a visible error state; the raw transcript is
    never touched by anything in here)."""
    cleaned = clean_transcript(segments)
    sections = segment_sections(cleaned)
    notes = build_basic_notes(cleaned, sections, lecture=lecture, language=language)
    if llm_enrich is not None:
        try:
            enhanced = llm_enrich(notes, notes["lecture"].get("language", language))
            if isinstance(enhanced, dict):
                notes = enhanced
        except Exception:
            # Any provider failure must never destroy the basic notes; the
            # caller (job worker) logs the exception.
            pass
    notes = normalize_notes(notes)
    problems = validate_notes(notes)
    if problems:
        raise ValueError("generated notes failed validation: " + "; ".join(problems))
    return notes
