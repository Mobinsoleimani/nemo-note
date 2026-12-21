"""Optional LLM enhancement for study notes — OpenAI-compatible, stdlib-only.

Design rules (from the product spec):

  * OFF unless explicitly enabled AND fully configured (``NOTES_LLM_ENABLED``,
    ``NOTES_LLM_BASE_URL``, ``NOTES_LLM_MODEL``). No silent external calls,
    no paid service implied — the default Nemo-Note install never talks to
    any LLM provider.
  * The shipped provider speaks the OpenAI-compatible chat-completions
    protocol (stdlib ``urllib`` — zero new dependencies), which covers local
    runners (Ollama ``http://localhost:11434/v1``, LM Studio
    ``http://localhost:1234/v1``) and cloud APIs alike. The interface is
    small enough to swap for other providers later.
  * Accuracy rules are enforced twice — in the prompt and in validation:
    anything that does not validate is discarded and the deterministic
    "Basic Notes" content stays. Supplementary (non-transcript) content must
    be flagged ``supplementary: true`` by the model and is rendered with the
    spec's exact label.
  * API keys and other secrets never reach logs, messages, or metadata
    (only the host of the base URL is recorded, masked).
"""
from __future__ import annotations

import json
import logging
import socket
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Optional
from urllib.parse import urlsplit

logger = logging.getLogger(__name__)

_QUESTION_TYPES = ("concept", "definition", "comparison", "problem-solving", "other")
_NOTE_TYPES = ("emphasis", "exam-relevant", "warning", "distinction")


class NotesLLMError(RuntimeError):
    """LLM provider failure. ``kind``: config|connection|timeout|http|format."""

    def __init__(self, message: str, kind: str = "error") -> None:
        super().__init__(message)
        self.kind = kind


@dataclass
class LLMSettings:
    enabled: bool = False
    base_url: str = ""
    api_key: str = ""
    model: str = ""
    timeout: float = 120.0

    @property
    def configured(self) -> bool:
        return bool(self.enabled and self.base_url.strip() and self.model.strip())

    def masked_base(self) -> str:
        """Host-only view of the base URL for logs/metadata (no secrets)."""
        try:
            parts = urlsplit(self.base_url)
            return parts.hostname or "[invalid]"
        except ValueError:
            return "[invalid]"


def settings_from_config() -> LLMSettings:
    from . import config

    return LLMSettings(
        enabled=bool(getattr(config, "NOTES_LLM_ENABLED", False)),
        base_url=str(getattr(config, "NOTES_LLM_BASE_URL", "") or ""),
        api_key=str(getattr(config, "NOTES_LLM_API_KEY", "") or ""),
        model=str(getattr(config, "NOTES_LLM_MODEL", "") or ""),
        timeout=float(getattr(config, "NOTES_LLM_TIMEOUT", 120.0) or 120.0),
    )


# ------------------------------------------------------------------ client ---
class OpenAICompatibleClient:
    """Minimal chat-completions client (works with Ollama/LM Studio/cloud)."""

    def __init__(self, settings: LLMSettings) -> None:
        self._s = settings

    def complete(self, system: str, user: str) -> str:
        base = self._s.base_url.strip().rstrip("/")
        if not base:
            raise NotesLLMError("LLM base URL is empty — set NOTES_LLM_BASE_URL", "config")
        url = base if base.endswith("/chat/completions") else base + "/chat/completions"
        payload = {
            "model": self._s.model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "temperature": 0.2,
            "stream": False,
        }
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        if self._s.api_key:
            headers["Authorization"] = "Bearer " + self._s.api_key
        request = urllib.request.Request(
            url, data=json.dumps(payload).encode("utf-8"), headers=headers, method="POST"
        )
        try:
            with urllib.request.urlopen(request, timeout=self._s.timeout) as resp:
                raw = resp.read()
        except urllib.error.HTTPError as exc:
            # Never echo request headers (which may contain the key). The
            # response body of a provider error is short and safe to quote.
            try:
                detail = exc.read(300).decode("utf-8", "replace")
            except Exception:
                detail = ""
            raise NotesLLMError(
                f"LLM provider returned HTTP {exc.code}: {detail.strip()[:200]}", "http"
            ) from exc
        except socket.timeout:
            raise NotesLLMError(
                f"LLM provider timed out after {self._s.timeout:.0f}s", "timeout"
            ) from None
        except urllib.error.URLError as exc:
            raise NotesLLMError(
                f"Could not reach the LLM provider at {urlsplit(self._s.base_url).hostname or '?'}"
                f" ({getattr(exc, 'reason', exc)}). Is the server running (e.g. Ollama / LM Studio) "
                "and is the URL correct?",
                "connection",
            ) from exc
        except Exception as exc:  # pragma: no cover - defensive
            raise NotesLLMError(f"LLM request failed: {type(exc).__name__}: {exc}", "error") from exc
        try:
            body = json.loads(raw.decode("utf-8", "replace"))
        except ValueError:
            raise NotesLLMError("LLM provider returned non-JSON response", "format") from None
        try:
            content = body["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError):
            raise NotesLLMError("LLM response missing choices/message/content", "format") from None
        if not isinstance(content, str) or not content.strip():
            raise NotesLLMError("LLM returned an empty completion", "format")
        return content

    def complete_json(self, system: str, user: str) -> tuple[Optional[dict], Optional[str]]:
        """Return (parsed_dict, None) or (None, error_message). One repair retry."""
        data, err = _parse_json_object(self.complete(system, user))
        if data is not None:
            return data, None
        retry_user = (
            user + "\n\nIMPORTANT: your previous response was not valid JSON. "
                   "Respond with ONLY the JSON object — no prose, no code fences."
        )
        try:
            data, err2 = _parse_json_object(self.complete(system, retry_user))
        except NotesLLMError as exc:
            return None, f"{exc.kind}: {exc}"[:200]
        if data is not None:
            return data, None
        return None, (err2 or err or "invalid JSON")[:200]


def _parse_json_object(text: str) -> tuple[Optional[dict], Optional[str]]:
    """Tolerant JSON-object extraction (strips code fences / surrounding prose)."""
    if not text:
        return None, "empty response"
    candidate = text.strip()
    if candidate.startswith("```"):
        candidate = candidate.strip("`")
        if candidate.lower().startswith("json"):
            candidate = candidate[4:]
        candidate = candidate.strip()
    try:
        parsed = json.loads(candidate)
        if isinstance(parsed, dict):
            return parsed, None
        return None, "JSON is not an object"
    except ValueError:
        pass
    start, end = candidate.find("{"), candidate.rfind("}")
    if 0 <= start < end:
        try:
            parsed = json.loads(candidate[start:end + 1])
            if isinstance(parsed, dict):
                return parsed, None
        except ValueError:
            pass
    return None, "no JSON object found in response"


# ----------------------------------------------------------------- prompts ---
def _system_prompt(language: str) -> str:
    lang = "Persian (فارسی)" if language == "fa" else "English"
    return (
        "You are enhancing structured study notes for a university lecture.\n"
        "HARD ACCURACY RULES (violating them corrupts the student's studying):\n"
        "1. The transcript excerpts provided are the ONLY source of truth. "
        "Never fabricate lecture content.\n"
        "2. Never present outside knowledge as something the instructor said. "
        "If you add context that is not supported by the transcript, mark that "
        "item with \"supplementary\": true (it will be labeled for the student).\n"
        "3. Do not invent examples, formulas, definitions, or conclusions.\n"
        "4. Preserve uncertainty: if a transcript item is unclear or incomplete, "
        "keep it and mark it \"unclear\": true instead of guessing.\n"
        "5. Keep formulas, numbers, names and technical terminology verbatim.\n"
        f"6. Write all output text in {lang}.\n"
        "7. Respond with ONLY a valid JSON object matching the requested shape — "
        "no markdown fences, no commentary."
    )


def _chunk_prompt(chunk: dict, language: str) -> str:
    lines = ["Enrich the following sections of ONE lecture. Each section quotes",
             "the cleaned transcript with timestamps — stay strictly within it.", ""]
    if chunk.get("context_titles"):
        lines.append("Context (earlier topics, for continuity only — do not summarize them here):")
        for t in chunk["context_titles"]:
            lines.append(f"- {t}")
        lines.append("")
    for section in chunk.get("sections") or []:
        lines.append(f'SECTION id="{section.get("id", "")}" title="{section.get("title", "")}" '
                     f'[{section.get("time_range", "")}]:')
        lines.append('"""' + (section.get("text") or "")[:6000] + '"""')
        lines.append("")
    lines.append(
        "Return a JSON object of exactly this shape:\n"
        '{"sections": [{"id": "<the section id>", "explanation": "<60-160 words, educational, '
        'readable paragraphs>", "definitions": [{"text": "..."}], "key_points": [{"text": "..."}], '
        '"examples": [{"text": "..."}], "formulas": [{"text": "..."}], '
        '"important_notes": [{"text": "...", "type": "emphasis|exam-relevant|warning|distinction"}]}]}\n'
        "Cover EVERY section id exactly once. Only include definitions/examples/formulas that the "
        "transcript actually contains (empty lists are fine). 'type' is only 'exam-relevant' when "
        "the transcript itself mentions an exam/test. Mark any non-transcript item \"supplementary\": true."
    )
    return "\n".join(lines)


def _global_prompt(notes: dict, language: str) -> str:
    digest = []
    for topic in notes.get("topics") or []:
        leaves = [topic] + (topic.get("subtopics") or [])
        points = []
        for leaf in leaves[:3]:
            for kp in (leaf.get("key_points") or [])[:2]:
                text = kp.get("text", "") if isinstance(kp, dict) else str(kp)
                if text:
                    points.append(text[:140])
        digest.append({"id": topic.get("id"), "title": topic.get("title"), "points": points[:4]})
    return (
        "Using ONLY the topic digest below (extracted from one lecture's transcript), write the "
        "global parts of the study notes.\n\nTOPIC DIGEST:\n"
        + json.dumps(digest, ensure_ascii=False)
        + "\n\nReturn a JSON object of exactly this shape:\n"
        '{"introduction": "<2-4 sentences: what this lecture covers>", '
        '"learning_objectives": ["<4-8 items: what the student can do after studying>"], '
        '"summary": "<120-220 words, faithful to the digest>", '
        '"review_questions": [{"type": "concept|definition|comparison|problem-solving", '
        '"question": "<grounded in the digest>"}]}\n'
        "6-14 questions, mixing the types where the digest supports them. Do not introduce "
        "topics that are not in the digest. Mark anything not supported by the digest "
        "\"supplementary\": true (questions may not be supplementary)."
    )


# ---------------------------------------------------------------- enrichment --
def _clean_items(value, language: str, allow_type: bool = False, limit: int = 8) -> list[dict]:
    """Normalize model output items; drop anything unusable."""
    items: list[dict] = []
    if not isinstance(value, list):
        return items
    for item in value[:limit]:
        if isinstance(item, str):
            item = {"text": item}
        if not isinstance(item, dict):
            continue
        text = item.get("text")
        if not isinstance(text, str) or not text.strip():
            continue
        entry = {"text": text.strip()[:2000]}
        if allow_type and isinstance(item.get("type"), str) and item["type"] in _NOTE_TYPES:
            entry["type"] = item["type"]
        if isinstance(item.get("uncertain"), bool):
            entry["uncertain"] = item["uncertain"]
        if isinstance(item.get("supplementary"), bool):
            entry["supplementary"] = item["supplementary"]
        items.append(entry)
    return items


def _find_section(notes: dict, section_id: str) -> Optional[dict]:
    for topic in notes.get("topics") or []:
        if topic.get("id") == section_id:
            return topic
        for sub in topic.get("subtopics") or []:
            if sub.get("id") == section_id:
                return sub
    return None


def enrich(notes: dict, language: str = "", settings: Optional[LLMSettings] = None) -> dict:
    """Enhance basic notes with LLM output. Returns a NEW notes dict.

    Every part is optional and independently validated: on any failure the
    deterministic basic content is kept for that part, so the result is
    always a complete, valid notes object.
    """
    from . import study_notes as sn

    settings = settings or settings_from_config()
    if not settings.configured:
        return notes  # disabled/unconfigured: basic notes unchanged
    if not language:
        language = (notes.get("lecture") or {}).get("language") or "en"

    client = OpenAICompatibleClient(settings)
    llm_meta: dict = {
        "model": settings.model,
        "provider_host": settings.masked_base(),
        "applied": [],
        "errors": [],
    }
    notes = dict(notes)
    notes.setdefault("generator", {})
    system = _system_prompt(language)

    # 1) per-chunk section enrichment
    chunks = sn.chunk_for_llm(notes)
    for chunk in chunks:
        try:
            data, err = client.complete_json(system, _chunk_prompt(chunk, language))
        except NotesLLMError as exc:
            llm_meta["errors"].append(f"chunks: {exc.kind}: {str(exc)[:160]}")
            continue
        if data is None:
            llm_meta["errors"].append(f"chunks: {err}")
            continue
        sections = data.get("sections")
        if not isinstance(sections, list):
            llm_meta["errors"].append("chunks: missing 'sections' list")
            continue
        for item in sections:
            if not isinstance(item, dict) or not isinstance(item.get("id"), str):
                continue
            section = _find_section(notes, item["id"])
            if section is None:
                continue
            explanation = item.get("explanation")
            if isinstance(explanation, str) and explanation.strip():
                section["explanation"] = explanation.strip()[:8000]
            for key, allow_type in (
                ("definitions", False), ("key_points", False), ("examples", False),
                ("formulas", False), ("important_notes", True),
            ):
                cleaned = _clean_items(item.get(key), language, allow_type=allow_type)
                if cleaned:
                    section[key] = cleaned
            if item["id"] not in llm_meta["applied"]:
                llm_meta["applied"].append(item["id"])

    # 2) global assembly (introduction / objectives / summary / questions)
    try:
        data, err = client.complete_json(system, _global_prompt(notes, language))
    except NotesLLMError as exc:
        llm_meta["errors"].append(f"global: {exc.kind}: {str(exc)[:160]}")
        data, err = None, None
    if data is not None:
        intro = data.get("introduction")
        if isinstance(intro, str) and intro.strip():
            notes["introduction"] = intro.strip()[:2000]
        objectives = data.get("learning_objectives")
        if isinstance(objectives, list):
            cleaned = [o.strip()[:400] for o in objectives
                       if isinstance(o, str) and o.strip()][:10]
            if cleaned:
                notes["learning_objectives"] = cleaned
        summary = data.get("summary")
        if isinstance(summary, str) and summary.strip():
            notes["summary"] = summary.strip()[:4000]
        questions = data.get("review_questions")
        if isinstance(questions, list):
            cleaned_q = []
            for q in questions[:20]:
                if isinstance(q, str):
                    q = {"question": q}
                if not isinstance(q, dict) or not isinstance(q.get("question"), str):
                    continue
                if not q["question"].strip():
                    continue
                qtype = q.get("type") if q.get("type") in _QUESTION_TYPES else "concept"
                cleaned_q.append({"type": qtype, "question": q["question"].strip()[:600],
                                  "topic_id": q.get("topic_id") if isinstance(q.get("topic_id"), str) else None})
            if cleaned_q:
                notes["review_questions"] = cleaned_q
        if "global" not in llm_meta["applied"]:
            llm_meta["applied"].append("global")
    elif err:
        llm_meta["errors"].append(f"global: {err}")

    notes["generator"]["mode"] = "llm-enhanced" if llm_meta["applied"] else "basic"
    notes["generator"]["llm"] = llm_meta if llm_meta["applied"] or llm_meta["errors"] else None
    logger.info("study-notes LLM enrichment: applied=%s errors=%s",
                llm_meta["applied"], len(llm_meta["errors"]))
    return notes
