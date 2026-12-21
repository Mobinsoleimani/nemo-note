"""Tests for the Structured Study Notes feature (local, fully offline).

Plain module-level test functions + plain asserts — the convention of
tests/run_all.py (the zero-dependency runner). pytest/unittest also work.

Covers, per the feature spec:
  * transcript cleaning (Persian / English / mixed, stutters, punctuation,
    uncertain sentences, missing timestamps),
  * topic segmentation (short / long / multi-topic lectures, boundaries,
    subtopics, empty transcripts),
  * grounded note generation (valid schema, no fabrication, chunking),
  * the optional LLM layer (disabled by default, malformed/failed responses
    fall back to basic notes, request payload correctness — all offline
    with fakes, never a real provider),
  * exports (Markdown, JSON, print-ready HTML with Persian RTL),
  * the HTTP API end-to-end (generate -> poll -> download -> edit ->
    regenerate), including raw-transcript immutability.

No real LLM, no network, no Google anywhere in this file.
"""
from __future__ import annotations

import contextlib
import json
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import numpy as np
import soundfile as sf
from fastapi.testclient import TestClient

from app import notes_llm
from app import study_notes as sn


# --------------------------------------------------------------- fixtures ---
class _Seg:
    def __init__(self, start: float, end: float, text: str):
        self.start, self.end, self.text = start, end, text


def _persian_lecture() -> list:
    """A synthetic multi-topic Persian lecture with cues and silences."""
    return [
        _Seg(0, 6, "سلام به همه. به جلسه امروز خوش آمدید."),
        _Seg(7, 14, "امروز درباره‌ی الگوریتم‌های جستجو صحبت می‌کنیم."),
        _Seg(15, 24, "جستجوی خطی ساده‌ترین روش است یعنی همه‌ی عناصر را بررسی می‌کنیم."),
        _Seg(25, 32, "این روش برای آرایه‌ی نامرتب هم کار می‌کند ولی کند است."),
        _Seg(40, 47, "حالا می‌رویم سراغ جستجوی دودویی."),                      # topic cue
        _Seg(48, 57, "جستجوی دودویی روی آرایه‌ی مرتب کار می‌کند و نیمه‌ها را حذف می‌کند."),
        _Seg(58, 66, "فرمول پیچیدگی log n است."),                             # formula
        _Seg(67, 76, "به عنوان مثال، در آرایه‌ای با یک میلیون عنصر بیست مقایسه لازم است."),
        _Seg(77, 84, "دقت کنید که آرایه باید حتماً مرتب باشد."),                # emphasis
        _Seg(100, 108, "مبحث بعدی، مرتب‌سازی حبابی است."),                      # topic cue
        _Seg(109, 118, "در مرتب‌سازی حبابی عناصر مجاور جابه‌جا می‌شوند."),
        _Seg(119, 126, "این روش برای آرایه‌های بزرگ کند است."),
        _Seg(127, 134, "تفاوت آن با جستجوی دودویی در پیچیدگی است."),            # distinction
        _Seg(150, 156, "در ادامه خلاصه‌ای می‌گوییم."),
        _Seg(157, 163, "امتحان وسط ترم شامل این مباحث خواهد بود."),             # exam cue
        _Seg(164, 170, "مرسی از توجه شما."),
    ]


def _english_lecture() -> list:
    return [
        _Seg(0, 5, "Welcome everyone to today's lecture on sorting."),
        _Seg(6, 12, "We will cover bubble sort and merge sort."),
        _Seg(20, 27, "Next topic, merge sort divides the array into halves."),
        _Seg(28, 35, "The formula for merge sort complexity is n log n."),
        _Seg(50, 57, "Now let's talk about stability in sorting algorithms."),
        _Seg(58, 65, "For example, merge sort is stable while quick sort is not."),
    ]


def _make_wav(path: Path, seconds: float = 3.0, sr: int = 16000) -> None:
    t = np.arange(int(seconds * sr)) / sr
    sf.write(path, (0.2 * np.sin(2 * np.pi * 220 * t)).astype(np.float32), sr)


@contextlib.contextmanager
def _patched(obj, name, value):
    """Minimal attribute patching (no mock framework needed)."""
    old = getattr(obj, name)
    setattr(obj, name, value)
    try:
        yield
    finally:
        setattr(obj, name, old)


def _llm_settings():
    return notes_llm.LLMSettings(enabled=True, base_url="http://x/v1", model="m")


def _basic_notes() -> dict:
    return sn.generate_notes(_persian_lecture(), lecture={"title": "ت"})


# ------------------------------------------------------------- cleaning -----
def test_persian_cleaning_preserves_text_and_zwnj():
    cleaned = sn.clean_transcript([
        _Seg(0, 5, "سلام به همه. امروز می‌خواهیم صحبت کنیم."),
    ])
    assert len(cleaned.sentences) == 2  # split at the full stop
    joined = " ".join(s.text for s in cleaned.sentences)
    assert "می‌خواهیم" in joined        # ZWNJ preserved
    assert "سلام به همه" in joined


def test_english_cleaning():
    cleaned = sn.clean_transcript([
        _Seg(0, 4, "this is a sentence.   this is another one."),
    ])
    assert len(cleaned.sentences) == 2
    assert cleaned.sentences[0].text.startswith("This")
    assert cleaned.sentences[1].text.startswith("This")


def test_mixed_technical_terms_preserved():
    text = "الگوریتم backpropagation در یادگیری عمیق یعنی گرادیان کاهشی."
    cleaned = sn.clean_transcript([_Seg(0, 6, text)])
    assert "backpropagation" in cleaned.sentences[0].text
    assert "گرادیان" in cleaned.sentences[0].text


def test_repeated_phrases_removed():
    cleaned = sn.clean_transcript([
        _Seg(0, 5, "که که این کلمه تکراری است و و باید تمیز شود"),
    ])
    assert cleaned.stats["repetitions_removed"] >= 1
    assert "که که" not in cleaned.sentences[0].text


def test_missing_punctuation_flags_uncertain():
    cleaned = sn.clean_transcript([
        _Seg(0, 4, "جمله بدون نقطه"),
        _Seg(4.2, 8, "ادامه‌ی صحبت"),
    ])
    assert any(s.uncertain for s in cleaned.sentences)


def test_missing_timestamps_do_not_crash():
    cleaned = sn.clean_transcript([_Seg(0.0, 0.0, "متن بدون زمان.")])
    assert len(cleaned.sentences) == 1
    notes = sn.generate_notes([_Seg(0.0, 0.0, "متن بدون زمان.")],
                              lecture={"title": "t"})
    assert sn.validate_notes(notes) == []


def test_numbers_and_equations_never_changed():
    text = "فرمول نهایی y = 2x + 3 است و مقدار x برابر 4 می‌شود."
    cleaned = sn.clean_transcript([_Seg(0, 5, text)])
    assert "y = 2x + 3" in cleaned.sentences[0].text
    assert "4" in cleaned.sentences[0].text


# --------------------------------------------------------- segmentation -----
def test_empty_transcript():
    cleaned = sn.clean_transcript([])
    assert sn.segment_sections(cleaned) == []
    notes = sn.generate_notes([], lecture={"title": "empty"})
    assert notes["topics"] == []
    assert notes["summary"] == ""
    assert sn.validate_notes(notes) == []


def test_short_lecture():
    sections = sn.segment_sections(sn.clean_transcript(_english_lecture()))
    assert len(sections) >= 1


def test_multi_topic_lecture_respects_cues_and_silences():
    sections = sn.segment_sections(sn.clean_transcript(_persian_lecture()))
    assert len(sections) >= 3
    for a, b in zip(sections, sections[1:]):
        assert a.end <= b.start + 0.01  # ordered, no overlap


def test_long_lecture_is_split_balanced():
    # ~31 minutes of continuous speech with no cues or silences:
    # MAX_TOPIC_S must split it into balanced, bounded topics.
    segs = []
    t = 0.0
    for i in range(60):
        segs.append(_Seg(t, t + 30, f"ادامه‌ی بحث شماره‌ی {i} درباره‌ی موضوع درسی."))
        t += 31
    sections = sn.segment_sections(sn.clean_transcript(segs))
    assert len(sections) > 1
    for s in sections:
        assert s.end - s.start <= sn.MAX_TOPIC_S + 1.0


def test_no_tiny_sections():
    sections = sn.segment_sections(sn.clean_transcript(_persian_lecture()))
    for s in sections:
        assert len(s.sentences) >= 2


def test_subtopics_for_long_topics():
    # One long topic (> MAX_SUBTOPIC_S): even sentences are cue-free, odd
    # sentences start with a weak discourse cue ("حالا"). Outer segmentation
    # must NOT split it (no strong cues, 1s silences), but subtopics should.
    segs = []
    t = 0.0
    for i in range(9):
        if i % 2:
            text = f"حالا در مورد زیرموضوع {i}: توضیح جدید."
        else:
            text = f"بخش اصلی {i}: ادامه‌ی مبحث بدون وقفه."
        segs.append(_Seg(t, t + 30, text))
        t += 31
    sections = sn.segment_sections(sn.clean_transcript(segs))
    topics = [s for s in sections if s.level == "topic"]
    assert len(topics) == 1
    subs = [s for s in sections if s.parent == topics[0].key]
    assert len(subs) >= 2, "a long topic should split into >=2 subtopics"


# ------------------------------------------------------- generation ---------
def test_valid_structured_output():
    notes = sn.generate_notes(
        _persian_lecture(),
        lecture={"title": "الگوریتم‌های جستجو", "duration_seconds": 170,
                 "transcript_id": "t1"},
    )
    assert sn.validate_notes(notes) == []
    assert notes["schema_version"] == "1.0"
    assert notes["topics"]
    topic = notes["topics"][0]
    for key in ("id", "title", "start_timestamp", "end_timestamp", "explanation",
                "definitions", "key_points", "examples", "formulas",
                "important_notes", "source_segments"):
        assert key in topic


def test_content_is_grounded_not_fabricated():
    notes = _basic_notes()
    cleaned = sn.clean_transcript(_persian_lecture())
    all_text = " ".join(s.text for s in cleaned.sentences)
    for sentence in notes["summary"].split(". "):
        sentence = sentence.strip().rstrip(". …")
        if len(sentence) > 15:
            assert sentence in all_text  # summary is extractive, verbatim


def test_extraction_buckets_filled():
    notes = _basic_notes()
    all_defs = sum(len(t["definitions"]) for t in notes["topics"])
    all_forms = sum(len(t["formulas"]) for t in notes["topics"])
    all_ex = sum(len(t["examples"]) for t in notes["topics"])
    all_notes = sum(len(t["important_notes"]) for t in notes["topics"])
    assert all_defs >= 1
    assert all_forms >= 1
    assert all_ex >= 1
    assert all_notes >= 1
    types = {n.get("type") for t in notes["topics"] for n in t["important_notes"]}
    assert "exam-relevant" in types  # the lecture mentions امتحان


def test_questions_grounded_and_typed():
    notes = _basic_notes()
    assert notes["review_questions"]
    for q in notes["review_questions"]:
        assert q["type"] in ("concept", "definition", "comparison", "problem-solving")
        assert q["question"].strip()


def test_missing_optional_fields_normalized():
    notes = sn.normalize_notes({"lecture": {"title": "x"}})
    assert sn.validate_notes(notes) == []
    assert notes["topics"] == []
    assert isinstance(notes["review_questions"], list)


def test_malformed_input_rejected_by_validator():
    problems = sn.validate_notes({"schema_version": 1, "lecture": [], "topics": {}})
    assert problems


def test_string_items_coerced():
    notes = {"schema_version": "1.0", "lecture": {"title": "t"},
             "topics": [{"id": "topic_001", "title": "T",
                         "definitions": ["a plain string definition"]}]}
    normalized = sn.normalize_notes(notes)
    assert normalized["topics"][0]["definitions"][0]["text"] == "a plain string definition"


def test_llm_chunking_with_context():
    notes = _basic_notes()
    big = dict(notes)
    topics = notes["topics"] * 4
    big["topics"] = [dict(t, id=f"{t['id']}_{i}") for i, t in enumerate(topics)]
    chunks = sn.chunk_for_llm(big, max_chars=1200)
    assert len(chunks) > 1
    assert chunks[1].get("context_titles"), "later chunks carry earlier topic titles"
    covered = [sid for c in chunks for sid in c["topic_ids"]]
    assert len(covered) == len(set(covered))  # every topic exactly once


# ------------------------------------------------------------- exports ------
def _export_notes() -> dict:
    return sn.generate_notes(_persian_lecture(), lecture={"title": "الگوریتم‌های جستجو"})


def test_markdown_structure():
    md = sn.render_markdown(_export_notes())
    assert "# الگوریتم‌های جستجو" in md
    assert "## " in md
    assert "###" in md
    import re
    assert re.search(r"\[\d{2}:\d{2}", md)  # timestamps present
    assert "Review questions" in md or "پرسش" in md


def test_markdown_formula_preserved():
    assert "log n" in sn.render_markdown(_export_notes())


def test_html_is_rtl_printable_and_selfcontained():
    html_doc = sn.render_html(_export_notes())
    assert 'dir="rtl"' in html_doc
    assert 'lang="fa"' in html_doc
    assert "@page" in html_doc                  # print CSS
    assert "الگوریتم‌های جستجو" in html_doc
    assert "<script" not in html_doc
    assert "https://cdn" not in html_doc        # no external resources
    assert "print-tip" in html_doc              # on-screen printing tip
    assert ".print-tip { display: none; }" in html_doc  # ...hidden in print


def test_html_mixed_language():
    notes = sn.generate_notes(
        _english_lecture()[:2] + [
            _Seg(20, 27, "Next topic, the formula n log n است."),
        ],
        lecture={"title": "Sorting"},
    )
    html_doc = sn.render_html(notes)
    assert "merge sort" in html_doc
    assert "است" in html_doc


def test_empty_notes_render_without_crash():
    notes = sn.normalize_notes({"lecture": {"title": "empty"}})
    assert sn.render_markdown(notes)
    assert "<html" in sn.render_html(notes)


def test_supplementary_label_rendered_verbatim():
    notes = json.loads(json.dumps(_export_notes()))
    notes["topics"][0]["definitions"].append(
        {"text": "Some extra context.", "supplementary": True}
    )
    assert sn.SUPPLEMENTARY_LABEL in sn.render_markdown(notes)
    assert "Supplementary Explanation" in sn.render_html(notes)


# ---------------------------------------------------------- LLM provider ----
def test_llm_disabled_by_default_never_calls_provider():
    notes = _basic_notes()
    calls = []

    class _Boom:
        def __init__(self, settings):
            calls.append(settings)

        def complete_json(self, system, user):
            raise AssertionError("must not be called when disabled")

    with _patched(notes_llm, "OpenAICompatibleClient", _Boom), \
            _patched(notes_llm, "settings_from_config", lambda: notes_llm.LLMSettings()):
        out = notes_llm.enrich(notes, "fa")
    assert calls == []
    assert out["generator"].get("mode") == "basic"


def test_llm_valid_enrichment_merges():
    notes = _basic_notes()
    topic_id = notes["topics"][0]["id"]
    chunk_payload = {
        "sections": [{
            "id": topic_id,
            "explanation": "توضیح غنی‌شده‌ی آزمایشی.",
            "definitions": [{"text": "تعریف غنی‌شده"}],
            "key_points": [{"text": "نکته‌ی کلیدی غنی‌شده"}],
        }],
    }
    global_payload = {"introduction": "مقدمه‌ی جدید",
                      "learning_objectives": ["هدف جدید"],
                      "summary": "خلاصه‌ی جدید",
                      "review_questions": [{"type": "concept", "question": "سؤال؟"}]}

    class _FakeClient:
        def __init__(self, settings):
            pass

        def complete_json(self, system, user):
            if f'id="{topic_id}"' in user:
                return json.loads(json.dumps(chunk_payload)), None
            return json.loads(json.dumps(global_payload)), None

    with _patched(notes_llm, "OpenAICompatibleClient", _FakeClient), \
            _patched(notes_llm, "settings_from_config", _llm_settings):
        out = notes_llm.enrich(notes, "fa")

    assert out["generator"]["mode"] == "llm-enhanced"
    found = False
    for topic in out["topics"]:
        for leaf in [topic] + (topic.get("subtopics") or []):
            if leaf["id"] == topic_id:
                assert leaf["explanation"] == "توضیح غنی‌شده‌ی آزمایشی."
                assert leaf["definitions"]
                found = True
    assert found
    assert out["introduction"] == "مقدمه‌ی جدید"
    assert out["summary"] == "خلاصه‌ی جدید"
    for topic in out["topics"]:
        assert isinstance(topic["source_segments"], list)  # grounding survives


def test_llm_malformed_response_keeps_basic():
    notes = _basic_notes()
    basics = [t.get("explanation") for t in notes["topics"]]

    class _Bad:
        def __init__(self, settings):
            pass

        def complete_json(self, system, user):
            return None, "no JSON object found in response"

    with _patched(notes_llm, "OpenAICompatibleClient", _Bad), \
            _patched(notes_llm, "settings_from_config", _llm_settings):
        out = notes_llm.enrich(notes, "fa")
    assert out["generator"]["mode"] == "basic"
    assert [t.get("explanation") for t in out["topics"]] == basics
    assert (out["generator"].get("llm") or {}).get("errors")


def test_llm_connection_error_keeps_basic_and_valid():
    notes = _basic_notes()

    class _Down:
        def __init__(self, settings):
            pass

        def complete_json(self, system, user):
            raise notes_llm.NotesLLMError("could not reach provider", "connection")

    with _patched(notes_llm, "OpenAICompatibleClient", _Down), \
            _patched(notes_llm, "settings_from_config", _llm_settings):
        out = notes_llm.enrich(notes, "fa")
    assert out["generator"]["mode"] == "basic"
    assert sn.validate_notes(out) == []


def test_llm_prompts_carry_accuracy_rules():
    system = notes_llm._system_prompt("fa")
    assert "Never fabricate" in system
    assert "supplementary" in system
    assert "ONLY a valid JSON object" in system
    chunk_prompt = notes_llm._chunk_prompt(
        {"context_titles": ["مبحث قبل"],
         "sections": [{"id": "topic_001", "title": "t",
                       "time_range": "00:00", "text": "x"}]}, "fa")
    assert "topic_001" in chunk_prompt
    assert "مبحث قبل" in chunk_prompt


def test_llm_client_payload_and_secret_hygiene():
    import urllib.request as urlreq

    captured = {}

    class _Resp:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return json.dumps({"choices": [{"message": {"content": "{}"}}]}).encode()

    def fake_urlopen(request, timeout=None):
        captured["url"] = request.full_url
        captured["headers"] = dict(request.headers)
        captured["body"] = json.loads(request.data.decode())
        captured["timeout"] = timeout
        return _Resp()

    settings = notes_llm.LLMSettings(
        enabled=True, base_url="http://localhost:11434/v1",
        api_key="super-secret-key", model="llama3.2", timeout=7.0)
    client = notes_llm.OpenAICompatibleClient(settings)
    with _patched(urlreq, "urlopen", fake_urlopen):
        out = client.complete("sys", "usr")
    assert out == "{}"
    assert captured["url"] == "http://localhost:11434/v1/chat/completions"
    assert captured["body"]["model"] == "llama3.2"
    assert captured["timeout"] == 7.0
    assert "super-secret-key" in captured["headers"].get("Authorization", "")
    # Secrets never leak into metadata/messages: only the masked host.
    assert settings.masked_base() == "localhost"
    err = notes_llm.NotesLLMError("connection failed", "connection")
    assert "super-secret-key" not in str(err)


# ------------------------------------------------------------- API flow -----
class _FakeASR:
    def transcribe(self, wav, sr, progress=None):
        segs = _persian_lecture()
        r = type("R", (), {})()
        r.segments = segs
        r.text = " ".join(s.text for s in segs)
        r.raw_text = r.text
        r.duration_sec = 170.0
        r.process_sec = 2.0
        r.window_count = 2
        if progress:
            progress(1.0, "transcribing 1/1")
        return r


def _wait_notes(client, job_id, timeout=30.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        s = client.get(f"/api/jobs/{job_id}/study-notes").json()
        if s["notes_status"] in ("done", "error"):
            return s
        time.sleep(0.05)
    raise AssertionError("study notes never finished")


def _run_flow(client, job_id, mutate=None):
    """Shared API flow: job is already done; run generation and checks."""
    raw_before = client.get(f"/api/jobs/{job_id}/download?format=txt").text
    if mutate:
        mutate(client, job_id)
        return raw_before

    r = client.post(f"/api/jobs/{job_id}/study-notes", json={"basic": True})
    assert r.status_code == 202, r.text
    # A second request while running is either accepted-queued or rejected as
    # busy — never a crash, never a duplicate run.
    r2 = client.post(f"/api/jobs/{job_id}/study-notes", json={})
    assert r2.status_code in (202, 409)
    s = _wait_notes(client, job_id)
    assert s["notes_status"] == "done", s.get("notes_error")
    assert s["has_notes"]

    md = client.get(f"/api/jobs/{job_id}/study-notes/download?format=md")
    assert md.status_code == 200
    assert "#" in md.text
    js = client.get(f"/api/jobs/{job_id}/study-notes/download?format=json").json()
    assert js["schema_version"] == "1.0"
    assert js["topics"]
    ht = client.get(f"/api/jobs/{job_id}/study-notes/download?format=html")
    assert ht.status_code == 200
    assert "print" in ht.text.lower()
    bad = client.get(f"/api/jobs/{job_id}/study-notes/download?format=xml")
    assert bad.status_code == 400

    raw_after = client.get(f"/api/jobs/{job_id}/download?format=txt").text
    assert raw_before == raw_after, "note generation must not touch the raw transcript"


def _with_app(job_runner):
    """Boot the app (stub ASR, temp output dir, isolated settings) and run."""
    from app import config as app_config
    from app import main as main_mod
    from app.main import app

    with tempfile.TemporaryDirectory() as td:
        wav = Path(td) / "a.wav"
        _make_wav(wav, 3.0)
        old_asr = main_mod.ShenavaASRService
        old_out = app_config.OUTPUT_DIR
        main_mod.ShenavaASRService = lambda: _FakeASR()
        app_config.OUTPUT_DIR = Path(td) / "out"
        try:
            with TestClient(app) as client:
                with open(wav, "rb") as fh:
                    job_id = client.post(
                        "/api/jobs", files={"file": ("lecture.wav", fh)}
                    ).json()["id"]
                for _ in range(200):
                    job = client.get(f"/api/jobs/{job_id}").json()
                    if job["status"] in ("done", "error"):
                        break
                    time.sleep(0.05)
                assert job["status"] == "done", job.get("error")
                job_runner(client, job_id)
        finally:
            main_mod.ShenavaASRService = old_asr
            app_config.OUTPUT_DIR = old_out


def test_api_full_flow():
    _with_app(lambda client, job_id: _run_flow(client, job_id))


def test_api_edit_and_regenerate():
    def mutate(client, job_id):
        r = client.post(f"/api/jobs/{job_id}/study-notes", json={"basic": True})
        assert r.status_code == 202
        s = _wait_notes(client, job_id)
        assert s["notes_status"] == "done", s.get("notes_error")
        notes = client.get(
            f"/api/jobs/{job_id}/study-notes/download?format=json").json()

        # invalid edit rejected with 400 + problems
        r = client.put(f"/api/jobs/{job_id}/study-notes/edited",
                       json={"notes": {"topics": "not-a-list"}})
        assert r.status_code == 400

        # valid edit saved and served by every format
        notes["summary"] = "خلاصه‌ی ویرایش‌شده"
        r = client.put(f"/api/jobs/{job_id}/study-notes/edited",
                       json={"notes": notes})
        assert r.status_code == 200, r.text
        s = client.get(f"/api/jobs/{job_id}/study-notes").json()
        assert s["has_edited"]
        served = client.get(
            f"/api/jobs/{job_id}/study-notes/download?format=json").json()
        assert served["summary"] == "خلاصه‌ی ویرایش‌شده"
        md = client.get(f"/api/jobs/{job_id}/study-notes/download?format=md").text
        assert "خلاصه‌ی ویرایش‌شده" in md

        # regeneration replaces the notes and discards the stale edit
        r = client.post(f"/api/jobs/{job_id}/study-notes", json={"basic": True})
        assert r.status_code == 202
        s = _wait_notes(client, job_id)
        assert s["notes_status"] == "done"
        s = client.get(f"/api/jobs/{job_id}/study-notes").json()
        assert not s["has_edited"]
        served = client.get(
            f"/api/jobs/{job_id}/study-notes/download?format=json").json()
        assert served["summary"] != "خلاصه‌ی ویرایش‌شده"

    _with_app(lambda client, job_id: _run_flow(client, job_id, mutate=mutate))


def test_api_missing_job_404():
    from app import config as app_config
    from app import main as main_mod
    from app.main import app

    class _Never:
        """ASR must never be used for these status calls."""

        def transcribe(self, *a, **k):
            raise AssertionError("ASR must not run in this test")

    with tempfile.TemporaryDirectory() as td:
        old_asr = main_mod.ShenavaASRService
        old_out = app_config.OUTPUT_DIR
        main_mod.ShenavaASRService = lambda: _Never()
        app_config.OUTPUT_DIR = Path(td) / "out"
        try:
            with TestClient(app) as client:
                assert client.get("/api/jobs/nope/study-notes").status_code == 404
                assert client.get(
                    "/api/jobs/nope/study-notes/download?format=md").status_code == 404
                assert client.post(
                    "/api/jobs/nope/study-notes", json={}).status_code == 404
        finally:
            main_mod.ShenavaASRService = old_asr
            app_config.OUTPUT_DIR = old_out
