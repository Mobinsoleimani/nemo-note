"""End-to-end pipeline tests with a fake ASR service (no model download needed).

Covers: upload spooling -> job worker -> transcript artifacts -> download files,
plus validation/rejection paths and audio I/O round-trips.
"""
from __future__ import annotations

import io
import json
import sys
import tempfile
import time
from pathlib import Path

import numpy as np
import soundfile as sf

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.audio_io import ensure_target_rate, load_audio  # noqa: E402
from app.jobs import DONE, ERROR, JobStore, JobSubmitError  # noqa: E402


# --------------------------------------------------------------- fake ASR ---
class _Seg:
    def __init__(self, start, end, text):
        self.start, self.end, self.text = start, end, text


class _Result:
    def __init__(self, segments, text, duration, process, windows):
        self.segments = segments
        self.text = text
        self.raw_text = text
        self.duration_sec = duration
        self.process_sec = process
        self.window_count = windows


class FakeASR:
    def __init__(self, fail: bool = False):
        self.fail = fail
        self.calls = 0

    def transcribe(self, wav, sr, progress=None):
        self.calls += 1
        if self.fail:
            raise RuntimeError("boom")
        if progress:
            progress(1.0, "done")
        dur = len(wav) / sr
        segs = [_Seg(0.5, 4.0, "سلام به همه"), _Seg(6.0, 9.0, "این یک آزمایش است")]
        return _Result(segs, "سلام به همه این یک آزمایش است", dur, 1.2, 2)


def _make_wav(path: Path, seconds: float = 3.0, sr: int = 16000) -> None:
    t = np.arange(int(seconds * sr)) / sr
    wav = (0.2 * np.sin(2 * np.pi * 220 * t)).astype(np.float32)
    sf.write(path, wav, sr)


def _wait(store: JobStore, job, timeout: float = 20.0):
    t0 = time.time()
    while time.time() - t0 < timeout:
        if job.status in (DONE, ERROR):
            return job
        time.sleep(0.05)
    raise AssertionError("job did not finish in time")


# ------------------------------------------------------------------ tests ---
def test_job_end_to_end():
    with tempfile.TemporaryDirectory() as td:
        out = Path(td)
        wav_path = out / "in.wav"
        _make_wav(wav_path)

        store = JobStore(FakeASR(), output_dir=out / "jobs")
        # Submit BEFORE starting the worker: the fake ASR finishes in
        # microseconds, so asserting "queued" after start() is a race that
        # flakes under load. With the worker stopped, "queued" is exact.
        with open(wav_path, "rb") as fh:
            job = store.submit("lecture.wav", fh)
        assert job.status == "queued"
        store.start()
        try:
            job = _wait(store, job)

            assert job.status == DONE, job.error
            assert job.progress == 1.0
            assert job.duration_sec is not None and job.duration_sec > 0
            assert job.rtf is not None

            files = Path(job.output_dir)
            for name in ("transcript.txt", "transcript.md", "transcript.srt", "transcript.json"):
                assert (files / name).is_file(), f"missing {name}"

            txt = (files / "transcript.txt").read_text(encoding="utf-8")
            assert "سلام به همه" in txt

            data = json.loads((files / "transcript.json").read_text(encoding="utf-8"))
            assert len(data["segments"]) == 2
            assert data["meta"]["source_name"] == "lecture.wav"

            assert job.nlm_state in ("ok", "skipped", "failed", "pending")
            # uploaded spool file is cleaned up
            assert not Path(job.upload_path).exists()
        finally:
            store.stop()


def test_unsupported_extension_rejected():
    with tempfile.TemporaryDirectory() as td:
        store = JobStore(FakeASR(), output_dir=Path(td))
        try:
            raised = False
            try:
                store.submit("notes.pdf", io.BytesIO(b"x" * 10))
            except JobSubmitError as exc:
                raised = True
                assert exc.status_code == 400
            assert raised, "pdf upload should be rejected"
        finally:
            store.stop()


def test_empty_upload_rejected():
    with tempfile.TemporaryDirectory() as td:
        store = JobStore(FakeASR(), output_dir=Path(td))
        try:
            raised = False
            try:
                store.submit("a.wav", io.BytesIO(b""))
            except JobSubmitError as exc:
                raised = True
                assert exc.status_code == 400
            assert raised, "empty upload should be rejected"
        finally:
            store.stop()


def test_oversize_upload_rejected():
    from app import config

    with tempfile.TemporaryDirectory() as td:
        store = JobStore(FakeASR(), output_dir=Path(td))
        store.start()
        old = config.MAX_UPLOAD_MB
        config.MAX_UPLOAD_MB = 0  # any content exceeds the limit
        try:
            raised = False
            try:
                store.submit("a.wav", io.BytesIO(b"y" * 2048))
            except JobSubmitError as exc:
                raised = True
                assert exc.status_code == 413
            assert raised, "oversize upload should be rejected"
        finally:
            config.MAX_UPLOAD_MB = old
            store.stop()


def test_asr_failure_marks_error():
    with tempfile.TemporaryDirectory() as td:
        out = Path(td)
        wav_path = out / "a.wav"
        _make_wav(wav_path)

        store = JobStore(FakeASR(fail=True), output_dir=out / "jobs")
        store.start()
        try:
            with open(wav_path, "rb") as fh:
                job = store.submit("a.wav", fh)
            job = _wait(store, job)
            assert job.status == ERROR
            assert "boom" in (job.error or "")
            assert job.finished_at is not None
        finally:
            store.stop()


def test_audio_io_roundtrip():
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "t.wav"
        sr = 44100
        t = np.arange(sr) / sr
        wav = (0.3 * np.sin(2 * np.pi * 440 * t)).astype(np.float32)
        sf.write(p, wav, sr)

        loaded, lsr = load_audio(p)
        assert lsr == 44100
        assert len(loaded) == sr

        w16, sr16 = ensure_target_rate(loaded, lsr)
        assert sr16 == 16000
        assert abs(len(w16) / 16000 - 1.0) < 0.05


def test_audio_io_stereo_mixdown():
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "stereo.wav"
        sr = 16000
        t = np.arange(sr) / sr
        left = 0.3 * np.sin(2 * np.pi * 440 * t)
        right = 0.3 * np.sin(2 * np.pi * 880 * t)
        sf.write(p, np.stack([left, right], axis=1), sr)

        loaded, lsr = load_audio(p)
        assert loaded.ndim == 1
        assert len(loaded) == sr