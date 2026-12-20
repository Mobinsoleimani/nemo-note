"""Tests for the NotebookLM connection flow, driven by a fake CLI.

A stand-in ``notebooklm`` executable simulates the real CLI's JSON outputs
(auth check, list, create, use, source add, auth logout, login). This gives
real coverage of the whole connection management logic — including the guided
login, session verification, disconnect, and sync-mode settings — without a
Google account or network access.
"""
from __future__ import annotations

import sys
import tempfile
import time
from pathlib import Path

import numpy as np
import soundfile as sf

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import app.jobs as jobs_mod  # noqa: E402
import app.notebooklm_auth as nlm_auth  # noqa: E402
import app.notebooklm_client as nlm_client  # noqa: E402
from app import settings as user_settings  # noqa: E402
from app.jobs import DONE, ERROR, JobStore  # noqa: E402
from app.notebooklm_client import NotebookLM, NotebookLMAuthError  # noqa: E402
from fake_cli import FakeCLIEnv  # noqa: E402

# ------------------------------------------------------------- fake ASR -----
class _Seg:
    def __init__(self, start, end, text):
        self.start, self.end, self.text = start, end, text


class _Result:
    def __init__(self, segments, text, duration, process, windows):
        self.segments, self.text, self.raw_text = segments, text, text
        self.duration_sec, self.process_sec, self.window_count = duration, process, windows


class FakeASR:
    def transcribe(self, wav, sr, progress=None):
        if progress:
            progress(1.0, "transcribing 1/1")
        dur = len(wav) / sr
        segs = [_Seg(0.5, 4.0, "سلام به همه")]
        return _Result(segs, "سلام به همه", dur, 0.5, 1)


def _make_wav(path: Path, seconds: float = 2.0, sr: int = 16000) -> None:
    t = np.arange(int(seconds * sr)) / sr
    sf.write(path, (0.2 * np.sin(2 * np.pi * 220 * t)).astype(np.float32), sr)


def _wait(store: JobStore, job, timeout: float = 20.0):
    t0 = time.time()
    while time.time() - t0 < timeout:
        if job.status in (DONE, ERROR):
            return job
        time.sleep(0.05)
    raise AssertionError("job did not finish in time")


# ------------------------------------------------------------------ tests ---
def test_auth_info_unauthenticated():
    with FakeCLIEnv():
        info = NotebookLM().auth_info()
        assert info["cli_found"] is True
        assert info["authenticated"] is False


def test_auth_info_authenticated_with_account():
    with FakeCLIEnv(authenticated=True):
        info = NotebookLM().auth_info()
        assert info["authenticated"] is True
        assert info["account"] == "student@example.com"


def test_auth_check_json_and_test_mode():
    with FakeCLIEnv(authenticated=True):
        res = NotebookLM().auth_check(test=True)
        assert res["ok"] is True
        res2 = NotebookLM().auth_check(test=False)
        assert res2["ok"] is True


def test_auth_check_doctor_fallback_when_no_json():
    with FakeCLIEnv(authenticated=True, no_json=True):
        res = NotebookLM().auth_check()
        assert res["ok"] is True
    with FakeCLIEnv(authenticated=False, no_json=True):
        res = NotebookLM().auth_check()
        assert res["ok"] is False


def test_list_notebooks_parses_json():
    with FakeCLIEnv(authenticated=True):
        notebooks = NotebookLM().list_notebooks()
        assert len(notebooks) == 2
        assert notebooks[0] == {"id": "nb-1", "title": "Notebook 1"}


def test_list_notebooks_raises_when_not_logged_in():
    with FakeCLIEnv():
        try:
            NotebookLM().list_notebooks()
            assert False, "should have raised"
        except NotebookLMAuthError:
            pass


def test_add_transcript_file_success():
    with FakeCLIEnv(authenticated=True):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "transcript.txt"
            p.write_text("سلام", encoding="utf-8")
            source_id, nb_id = NotebookLM().add_transcript_file(p, "عنوان")
            assert source_id == "src-abc12345"
            assert nb_id is None  # used the CLI's current notebook


def test_add_transcript_file_autoccreates_notebook():
    with FakeCLIEnv(authenticated=True, no_current=True):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "transcript.txt"
            p.write_text("سلام", encoding="utf-8")
            source_id, nb_id = NotebookLM().add_transcript_file(p, "درس اول")
            assert source_id == "src-abc12345"
            assert nb_id == "nb-new"  # created a fresh notebook for this lecture


def test_add_transcript_file_auth_error_is_typed():
    with FakeCLIEnv():
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "transcript.txt"
            p.write_text("سلام", encoding="utf-8")
            try:
                NotebookLM().add_transcript_file(p, "t")
                assert False, "should have raised"
            except NotebookLMAuthError:
                pass


def test_disconnect_clears_session():
    with FakeCLIEnv(authenticated=True):
        nlm = NotebookLM()
        assert nlm.auth_info()["authenticated"] is True
        nlm.disconnect()
        assert nlm.auth_info()["authenticated"] is False


def test_login_flow_success_and_verification():
    with FakeCLIEnv():  # starts unauthenticated; fake login flips it
        mgr = nlm_auth.NotebookLMLogin()
        started, msg = mgr.start()
        assert started is True
        assert mgr.state == "running"
        deadline = time.time() + 10
        while mgr.state == "running" and time.time() < deadline:
            time.sleep(0.1)
        assert mgr.state == "success", mgr.message
        assert mgr.account == "student@example.com"
        # Session must actually verify afterwards.
        assert NotebookLM().auth_info()["authenticated"] is True


def test_login_flow_reports_failure_without_claiming_success():
    with FakeCLIEnv(fail_login=True, login_sleep=0.1):
        mgr = nlm_auth.NotebookLMLogin()
        started, _ = mgr.start()
        assert started is True
        deadline = time.time() + 10
        while mgr.state == "running" and time.time() < deadline:
            time.sleep(0.1)
        assert mgr.state == "failed"
        assert "chrome-headless-shell" in mgr.message  # the CLI's error tail


def test_login_cancel():
    with FakeCLIEnv(login_sleep=5):
        mgr = nlm_auth.NotebookLMLogin()
        started, _ = mgr.start()
        assert started is True
        time.sleep(0.2)
        assert mgr.cancel() is True
        assert mgr.state == "cancelled"


def test_login_without_cli_reports_clearly():
    with FakeCLIEnv() as env:
        # Remove the CLI by pointing find_cli at nothing.
        for mod in (nlm_client, nlm_auth, jobs_mod):
            mod.find_cli = lambda: None
        mgr = nlm_auth.NotebookLMLogin()
        started, msg = mgr.start()
        assert started is False
        assert "not found" in msg.lower()


def test_settings_precedence_and_validation():
    with FakeCLIEnv():
        assert user_settings.effective_mode() == "off"  # config default: explicit consent per upload
        user_settings.save(notebooklm_mode="off")
        assert user_settings.effective_mode() == "off"
        user_settings.save(notebook_id="nb-9")
        assert user_settings.effective_notebook_id() == "nb-9"
        try:
            user_settings.save(notebooklm_mode="bogus")
            assert False, "should have raised"
        except ValueError:
            pass
        user_settings.save(notebooklm_mode="auto")
        assert user_settings.effective_mode() == "auto"  # saved setting wins over the default
        user_settings.save(notebooklm_mode=None, notebook_id=None)
        assert user_settings.effective_mode() == "off"   # falls back to the config default


def test_push_respects_mode_off_but_manual_push_forces():
    with FakeCLIEnv(authenticated=True, no_current=True):
        with tempfile.TemporaryDirectory() as td:
            out = Path(td)
            wav_path = out / "a.wav"
            _make_wav(wav_path)
            user_settings.save(notebooklm_mode="off")

            store = JobStore(FakeASR(), output_dir=out / "jobs")
            store.start()
            try:
                with open(wav_path, "rb") as fh:
                    job = store.submit("a.wav", fh)
                job = _wait(store, job)
                assert job.status == DONE, job.error
                assert job.nlm_state == "skipped"  # auto-sync disabled

                # Manual push ignores the off switch (student explicitly asked).
                store.push_job_to_notebooklm(job)
                assert job.nlm_state == "ok", job.nlm_message
                assert job.notebook_id == "nb-new"
            finally:
                store.stop()


def test_push_when_not_connected_fails_gracefully():
    with FakeCLIEnv():  # unauthenticated
        # Sync is off by default (explicit consent per upload); this test
        # exercises the push path, so opt in to syncing explicitly.
        user_settings.save(notebooklm_mode="auto")
        with tempfile.TemporaryDirectory() as td:
            out = Path(td)
            wav_path = out / "a.wav"
            _make_wav(wav_path)
            store = JobStore(FakeASR(), output_dir=out / "jobs")
            store.start()
            try:
                with open(wav_path, "rb") as fh:
                    job = store.submit("a.wav", fh)
                job = _wait(store, job)
                assert job.status == DONE  # transcription itself must succeed
                assert job.nlm_state == "failed"
                assert "not connected" in job.nlm_message.lower()
            finally:
                store.stop()