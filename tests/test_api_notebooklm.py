"""API-level tests for the NotebookLM connection endpoints.

Drives the real FastAPI endpoints with the fake CLI fixture: status shape,
the full connect flow (start -> poll -> verified success), invalid email,
friendly failure messages (no stack traces), cancellation, conflicts,
notebook listing when unauthenticated, settings round-trips, disconnect,
and the global exception handler (JSON error, never a raw traceback).

The app is used WITHOUT its lifespan (no ASR model load) because these
endpoints do not touch the transcription store — keeping the suite fast.
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402
from app.notebooklm_auth import LOGIN  # noqa: E402
from fake_cli import FakeCLIEnv  # noqa: E402

# A route that raises an unhandled exception, used once to verify the global
# exception handler. Removed again after its test runs.
@app.get("/__test_boom")
def _test_boom():
    raise RuntimeError("secret internal detail")


_client = TestClient(app)  # no context manager: skips the ASR model lifespan


def _reset_login():
    LOGIN.state = "idle"
    LOGIN.message = ""
    LOGIN.account = None
    LOGIN._proc = None
    # Bump the epoch so any watcher thread still winding down from a previous
    # test is inert (it can no longer match the current epoch).
    LOGIN._epoch += 1


def _wait_login(client, expected, timeout=15.0):
    t0 = time.time()
    data = {}
    while time.time() - t0 < timeout:
        data = client.get("/api/notebooklm/login/status").json()
        if data["login"]["state"] in expected:
            return data["login"]
        time.sleep(0.15)
    raise AssertionError(f"login state never reached {expected}: {data}")


# ------------------------------------------------------------------ tests ---
def test_status_endpoint_shape():
    with FakeCLIEnv():
        r = _client.get("/api/notebooklm/status")
        assert r.status_code == 200
        d = r.json()
        for key in ("cli_found", "authenticated", "account", "detail", "mode", "login"):
            assert key in d, f"missing key: {key}"
        assert d["cli_found"] is True
        assert d["authenticated"] is False


def test_login_success_flow_via_api():
    _reset_login()
    with FakeCLIEnv(login_sleep=0.8):
        r = _client.post("/api/notebooklm/login", json={"email": "student@example.com"})
        assert r.status_code == 200
        assert r.json()["login"]["state"] == "running"

        login = _wait_login(_client, {"success", "failed"})
        assert login["state"] == "success", login["message"]
        assert login["account"] == "student@example.com"

        # The session must actually verify before the UI may show "connected".
        status = _client.get("/api/notebooklm/status").json()
        assert status["authenticated"] is True
        assert status["account"] == "student@example.com"


def test_login_invalid_email_rejected():
    _reset_login()
    with FakeCLIEnv():
        r = _client.post("/api/notebooklm/login", json={"email": "not-an-email"})
        assert r.status_code == 400
        assert "valid email" in r.json()["detail"].lower()


def test_login_failure_message_is_friendly():
    _reset_login()
    with FakeCLIEnv(fail_login=True, login_sleep=0.2):
        r = _client.post("/api/notebooklm/login", json={})
        assert r.status_code == 200
        login = _wait_login(_client, {"failed"})
        message = login["message"]
        # Actionable reason, never a raw stack trace.
        assert "browser" in message.lower() or "chromium" in message.lower()
        assert "Traceback" not in message
        assert not any(line.strip().startswith("at ") for line in message.splitlines())


def test_login_cancel_via_api():
    _reset_login()
    with FakeCLIEnv(login_sleep=5):
        _client.post("/api/notebooklm/login", json={})
        time.sleep(0.3)
        r = _client.post("/api/notebooklm/login/cancel")
        assert r.status_code == 200
        assert r.json()["login"]["state"] == "cancelled"
        # The watcher thread must not overwrite the cancelled outcome.
        time.sleep(0.6)
        assert _client.get("/api/notebooklm/login/status").json()["login"]["state"] == "cancelled"


def test_login_conflict_when_already_running():
    _reset_login()
    with FakeCLIEnv(login_sleep=5):
        _client.post("/api/notebooklm/login", json={})
        r = _client.post("/api/notebooklm/login", json={})
        assert r.status_code == 409
        assert "already running" in r.json()["detail"].lower()
        _client.post("/api/notebooklm/login/cancel")


def test_notebooks_unauthenticated():
    with FakeCLIEnv():
        d = _client.get("/api/notebooklm/notebooks").json()
        assert d == {"ok": False, "error": "not_authenticated", "notebooks": []}


def test_notebooks_authenticated_lists():
    with FakeCLIEnv(authenticated=True):
        d = _client.get("/api/notebooklm/notebooks").json()
        assert d["ok"] is True
        assert len(d["notebooks"]) == 2


def test_settings_mode_roundtrip():
    with FakeCLIEnv():
        r = _client.post("/api/notebooklm/settings", json={"mode": "off"})
        assert r.status_code == 200
        assert r.json()["mode"] == "off"
        assert _client.get("/api/notebooklm/status").json()["mode"] == "off"
        r = _client.post("/api/notebooklm/settings", json={"mode": "bogus"})
        assert r.status_code == 400


def test_disconnect_via_api():
    _reset_login()
    with FakeCLIEnv(authenticated=True):
        assert _client.get("/api/notebooklm/status").json()["authenticated"] is True
        r = _client.post("/api/notebooklm/disconnect")
        assert r.status_code == 200
        assert _client.get("/api/notebooklm/status").json()["authenticated"] is False


def test_unhandled_exception_returns_json_not_stacktrace():
    with FakeCLIEnv():
        # No context manager: skips the ASR lifespan; the handler answers
        # before the exception can propagate, so raise_server_exceptions
        # only guards against a broken handler.
        boom_client = TestClient(app, raise_server_exceptions=False)
        r = boom_client.get("/__test_boom")
        assert r.status_code == 500
        detail = r.json()["detail"]
        assert "secret internal detail" not in detail
        assert "Internal server error" in detail
    # Keep the route out of the real app for any later use.
    app.router.routes = [
        rt for rt in app.router.routes if getattr(rt, "path", "") != "/__test_boom"
    ]