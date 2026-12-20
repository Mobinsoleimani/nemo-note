"""Reliability regression tests for the NotebookLM login flow.

Covers the races and failure modes found in the authentication-timeout
investigation:

  * stale-watcher overwrite (cancel -> immediate retry, timeout -> retry),
  * timeout vs. an already-saved session (must verify, never discard),
  * process-tree termination (no orphaned CLI/Chromium after cancel/shutdown),
  * application shutdown during an active login,
  * proxy environment detection with credential masking,
  * error classification (network failures must not look like auth failures),
  * passive test-connection checks,
  * "no success without verification" and "verification unavailable is not
    failure".

Everything runs against the fake CLI (tests/fake_cli.py) — no real Google
credentials, no network access, no browser.
"""
from __future__ import annotations

import contextlib
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import app.notebooklm_auth as nlm_auth  # noqa: E402
import app.notebooklm_client as nlm_client  # noqa: E402
from app import config  # noqa: E402
from fake_cli import FakeCLIEnv  # noqa: E402


# --------------------------------------------------------------- helpers ---
@contextlib.contextmanager
def _patched_config(**kwargs):
    """Temporarily override app.config values (restored on exit)."""
    old = {}
    try:
        for key, value in kwargs.items():
            old[key] = getattr(config, key)
            setattr(config, key, value)
        yield
    finally:
        for key, value in old.items():
            setattr(config, key, value)


def _wait_state(mgr, expected, timeout: float = 12.0) -> str:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if mgr.state in expected:
            return mgr.state
        time.sleep(0.05)
    raise AssertionError(
        f"login state never reached {expected}; last state={mgr.state!r} "
        f"message={mgr.message!r}"
    )


def _reset_shared_login():
    """Return the module-level LOGIN singleton to a clean state."""
    LOGIN = nlm_auth.LOGIN
    with LOGIN._lock:
        LOGIN.state = nlm_auth.IDLE
        LOGIN.message = ""
        LOGIN.account = None
        LOGIN._proc = None
        LOGIN._epoch += 1  # inertialize any stray watcher from other tests


def _pid_is_alive(pid: int) -> bool:
    """True if the pid exists and is not a zombie (killed-but-unreaped)."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    try:
        with open(f"/proc/{pid}/stat", "rb") as fh:
            state = fh.read().rsplit(b")", 1)[1].split()[0]
        return state != b"Z"
    except OSError:
        # Non-Linux or unreadable: treat existence as alive (conservative).
        return True


# ------------------------------------------------------- watcher races -------
def test_cancel_then_immediate_retry():
    """The canonical race: cancel, then retry in the same breath.

    Attempt 1's watcher thread wakes up from the killed process *after*
    attempt 2 has started. With the epoch guard it must stay inert; without
    it, attempt 2 is corrupted to 'failed (code -9)' while its browser is
    still open (the exact production bug).
    """
    _reset_shared_login()
    with FakeCLIEnv(login_sleep=3):
        mgr = nlm_auth.NotebookLMLogin()
        started, _ = mgr.start()
        assert started is True
        assert mgr.state == "running"
        assert mgr.cancel() is True
        assert mgr.state == "cancelled"

        started2, _ = mgr.start()  # immediate retry — must be accepted
        assert started2 is True

        # The stale watcher from attempt 1 must never touch attempt 2.
        for _ in range(20):
            assert mgr.state == "running", (
                f"stale watcher corrupted the new attempt: "
                f"state={mgr.state!r} message={mgr.message!r}"
            )
            assert "-9" not in mgr.message
            time.sleep(0.1)

        assert _wait_state(mgr, {"success"}) == "success"
        assert mgr.account == "student@example.com"


def test_two_sequential_attempts():
    """A failed attempt is followed by a successful one on the same manager."""
    _reset_shared_login()
    with FakeCLIEnv(fail_login=True, login_sleep=0.2) as env:
        mgr = nlm_auth.NotebookLMLogin()
        started, _ = mgr.start()
        assert started is True
        assert _wait_state(mgr, {"failed"}) == "failed"
        message = mgr.message.lower()
        assert "browser" in message or "chromium" in message

        env.set_state(fail_login=False, login_sleep=0.2)
        started2, _ = mgr.start()
        assert started2 is True
        assert _wait_state(mgr, {"success"}) == "success"
        assert mgr.account == "student@example.com"


def test_retry_after_timeout_is_safe():
    """Timeout, then a fresh attempt: the timed-out watcher must stay inert."""
    _reset_shared_login()
    with FakeCLIEnv(hang_no_save=True) as env, _patched_config(
        NOTEBOOKLM_LOGIN_TIMEOUT=1.0, NOTEBOOKLM_LOGIN_GRACE=0.0,
    ):
        mgr = nlm_auth.NotebookLMLogin()
        started, _ = mgr.start()
        assert started is True
        assert _wait_state(mgr, {"timeout", "failed"}) == "timeout"

        env.set_state(hang_no_save=False, login_sleep=0.2)
        started2, _ = mgr.start()
        assert started2 is True
        assert _wait_state(mgr, {"success"}) == "success"


# ------------------------------------------------------ timeout handling -----
def test_timeout_after_session_saved_reports_success():
    """The CLI saved the session but a post-login step hung.

    The app's deadline may hit first; it must verify the saved session before
    reporting anything. A completed sign-in must never be discarded.
    """
    _reset_shared_login()
    with FakeCLIEnv(save_then_hang=True, login_sleep=0.2), _patched_config(
        NOTEBOOKLM_LOGIN_TIMEOUT=1.0, NOTEBOOKLM_LOGIN_GRACE=0.0,
    ):
        mgr = nlm_auth.NotebookLMLogin()
        started, _ = mgr.start()
        assert started is True
        state = _wait_state(mgr, {"success", "failed", "timeout"})
        assert state == "success", mgr.message


def test_timeout_without_session_reports_timeout():
    """Genuine timeout with nothing saved -> TIMEOUT state, not SUCCESS."""
    _reset_shared_login()
    with FakeCLIEnv(hang_no_save=True), _patched_config(
        NOTEBOOKLM_LOGIN_TIMEOUT=1.0, NOTEBOOKLM_LOGIN_GRACE=0.0,
    ):
        mgr = nlm_auth.NotebookLMLogin()
        started, _ = mgr.start()
        assert started is True
        state = _wait_state(mgr, {"timeout", "failed", "success"})
        assert state == "timeout", mgr.message
        assert "timed out" in mgr.message.lower()


def test_timeout_during_browser_install_hints_retry():
    """First-use Chromium download eats the budget -> actionable message."""
    _reset_shared_login()
    with FakeCLIEnv(install_hang=True), _patched_config(
        NOTEBOOKLM_LOGIN_TIMEOUT=1.0, NOTEBOOKLM_LOGIN_GRACE=0.0,
    ):
        mgr = nlm_auth.NotebookLMLogin()
        started, _ = mgr.start()
        assert started is True
        assert _wait_state(mgr, {"timeout"}) == "timeout"
        lowered = mgr.message.lower()
        assert "download" in lowered or "prepar" in lowered, mgr.message


def test_verification_unavailable_is_not_a_failure():
    """Login exits 0 but the session check cannot run -> 'unverified'."""
    _reset_shared_login()
    with FakeCLIEnv(login_sleep=0.2, auth_check_hang=True), _patched_config(
        NOTEBOOKLM_AUTH_CHECK_TIMEOUT=1.0,
    ):
        mgr = nlm_auth.NotebookLMLogin()
        started, _ = mgr.start()
        assert started is True
        state = _wait_state(mgr, {"unverified", "failed", "success"}, timeout=15.0)
        assert state == "unverified", mgr.message
        assert "test connection" in mgr.message.lower()


def test_no_success_without_verification():
    """CLI exits 0 claiming success but saves no session -> FAILED."""
    _reset_shared_login()
    with FakeCLIEnv(login_no_save=True, login_sleep=0.2):
        mgr = nlm_auth.NotebookLMLogin()
        started, _ = mgr.start()
        assert started is True
        state = _wait_state(mgr, {"failed", "success", "unverified"})
        assert state == "failed", mgr.message
        assert "no valid session" in mgr.message.lower()


# ---------------------------------------------------- process lifecycle ------
def test_cancel_kills_process_tree():
    """Cancellation must kill the CLI *and* the processes it spawned."""
    if os.name != "posix":
        # POSIX process-group semantics; the Windows path uses taskkill /T /F
        # (reviewed separately — see README "NotebookLM: login troubleshooting").
        print("  [SKIP] POSIX process-group test (non-POSIX platform)")
        return
    _reset_shared_login()
    with FakeCLIEnv(login_sleep=30, spawn_child=True) as env:
        mgr = nlm_auth.NotebookLMLogin()
        started, _ = mgr.start()
        assert started is True

        child_pid = None
        deadline = time.time() + 10
        while time.time() < deadline:
            child_pid = env.child_pid
            if child_pid:
                break
            time.sleep(0.05)
        assert child_pid, "fake CLI did not record a child pid"
        assert _pid_is_alive(child_pid), "test setup: child should be running"

        assert mgr.cancel() is True

        deadline = time.time() + 10
        while time.time() < deadline:
            if not _pid_is_alive(child_pid):
                break
            time.sleep(0.05)
        else:
            raise AssertionError(
                f"child process {child_pid} survived cancellation "
                "(orphaned browser scenario)"
            )
        assert mgr._proc is not None and mgr._proc.poll() is not None


def test_shutdown_during_login_cancels_and_kills():
    """Lifespan shutdown cancels an in-flight login (no orphans on restart)."""
    from fastapi.testclient import TestClient

    import app.main as main_mod
    from app.main import app

    _reset_shared_login()

    class _StubASR:
        """Stands in for ShenavaASRService (no model load in tests)."""

    original = main_mod.ShenavaASRService
    main_mod.ShenavaASRService = _StubASR
    try:
        with FakeCLIEnv(login_sleep=30):
            with TestClient(app) as client:
                response = client.post("/api/notebooklm/login", json={})
                assert response.status_code == 200, response.text
                assert nlm_auth.LOGIN.state == "running"
                proc = nlm_auth.LOGIN._proc
                assert proc is not None and proc.poll() is None

            # Leaving the TestClient context runs the lifespan shutdown.
            assert nlm_auth.LOGIN.state == "cancelled", nlm_auth.LOGIN.message
            assert proc.poll() is not None, "login process survived shutdown"
    finally:
        main_mod.ShenavaASRService = original
        _reset_shared_login()


# ------------------------------------------------------- proxy handling ------
def test_proxy_env_detected_and_credentials_masked():
    """Proxy env vars are surfaced (credentials stripped) in the login notice."""
    _reset_shared_login()
    keys = ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY",
            "http_proxy", "https_proxy", "all_proxy")
    saved = {key: os.environ.get(key) for key in keys}
    os.environ["HTTPS_PROXY"] = "http://alice:s3cret@proxy.internal:8080"
    os.environ["ALL_PROXY"] = "socks5://bob:hunter2@socks.local:1080"
    try:
        with FakeCLIEnv(login_sleep=0.3):
            mgr = nlm_auth.NotebookLMLogin()
            started, message = mgr.start()
            assert started is True
            blob = f"{message} {mgr.status()['message']}"
            assert "proxy" in blob.lower()
            assert "proxy.internal:8080" in blob
            assert "socks.local:1080" in blob
            # Credentials must never appear — not in the UI message, not in
            # the status payload.
            for secret in ("alice", "s3cret", "bob", "hunter2"):
                assert secret not in blob, f"proxy credential leaked: {secret}"
            mgr.cancel()
    finally:
        for key, value in saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def test_login_browser_option_propagates_and_validates():
    """NOTEBOOKLM_LOGIN_BROWSER is passed to the CLI; bad values are rejected."""
    _reset_shared_login()
    with FakeCLIEnv(login_sleep=0.2) as env, _patched_config(
        NOTEBOOKLM_LOGIN_BROWSER="chrome",
    ):
        mgr = nlm_auth.NotebookLMLogin()
        started, _ = mgr.start()
        assert started is True
        assert _wait_state(mgr, {"success"}) == "success"
        login_calls = [a for a in env.invocations if a and a[0] == "login"]
        assert login_calls, "login was never invoked"
        argv = login_calls[0]
        assert "--browser" in argv
        assert argv[argv.index("--browser") + 1] == "chrome"
        assert "--browser-timeout" in argv

    with FakeCLIEnv(), _patched_config(NOTEBOOKLM_LOGIN_BROWSER="netscape"):
        mgr = nlm_auth.NotebookLMLogin()
        started, message = mgr.start()
        assert started is False
        assert "not supported" in message.lower()
        # The guidance must list both mechanisms the CLI supports.
        assert "chromium" in message and "firefox" in message


# --------------------------------------------------- error classification ----
def test_network_error_not_classified_as_auth():
    """A DNS/connectivity failure must not be reported as an auth problem."""
    with FakeCLIEnv(network_error=True):
        nlm = nlm_client.NotebookLM()
        try:
            nlm.list_notebooks()
            raise AssertionError("network failure did not raise")
        except nlm_client.NotebookLMAuthError:
            raise AssertionError("network failure misclassified as auth failure")
        except nlm_client.NotebookLMNetworkError as exc:
            assert exc.kind == "network"
            assert "session may still be valid" in str(exc)


def test_proxy_error_classified_as_proxy():
    with FakeCLIEnv():  # CLI present; feed the classifier directly
        message = ("Using SOCKS proxy, but the 'socksio' package is not installed. "
                   "Run: pip install httpx[socks]")
        assert nlm_client._classify_failure(message) == "proxy"


def test_auth_error_still_classified_as_auth():
    with FakeCLIEnv():  # unauthenticated fake CLI
        try:
            nlm_client.NotebookLM().list_notebooks()
            raise AssertionError("expected an auth error")
        except nlm_client.NotebookLMAuthError as exc:
            assert exc.kind == "auth"


def test_jobs_report_network_failure_as_network():
    """End-to-end: a sync blocked by the network says 'network', not 'expired'."""
    from test_notebooklm_flow import FakeASR, _make_wav
    from app.jobs import DONE, JobStore

    with FakeCLIEnv(network_error=True, authenticated=True):
        # Sync is off by default; this test exercises the sync path.
        from app import settings as user_settings
        user_settings.save(notebooklm_mode="auto")
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            out = Path(td)
            wav_path = out / "a.wav"
            _make_wav(wav_path)
            store = JobStore(FakeASR(), output_dir=out / "jobs")
            store.start()
            try:
                with open(wav_path, "rb") as fh:
                    job = store.submit("a.wav", fh)
                deadline = time.time() + 20
                while job.status not in (DONE, "error") and time.time() < deadline:
                    time.sleep(0.05)
                assert job.status == DONE, job.error
                assert job.nlm_state == "failed"
                lowered = job.nlm_message.lower()
                assert "network" in lowered or "proxy" in lowered, job.nlm_message
                assert "not connected" not in lowered, job.nlm_message
            finally:
                store.stop()


def test_test_connection_is_passive():
    """Health checks use the CLI's read-only --passive token test."""
    with FakeCLIEnv(authenticated=True) as env:
        res = nlm_client.NotebookLM().auth_check(test=True)
        assert res["ok"] is True
        calls = [a for a in env.invocations if a[:2] == ["auth", "check"]]
        assert calls, "auth check was never invoked"
        argv = calls[0]
        assert "--test" in argv
        assert "--passive" in argv


# ------------------------------------------------- Google 403 (access block) --
def test_classifier_maps_http_statuses():
    """403 -> access(blocked); 401 -> auth; 429/5xx -> network."""
    classify = nlm_client._classify_failure
    assert classify("Unexpected error: Client error '403 Forbidden' for url "
                    "'https://notebook.google.com/'") == "access"
    # The exact production envelope observed in the field:
    assert classify('{"error": true, "code": "UNEXPECTED_ERROR", "message": '
                    '"Unexpected error: Client error \'403 Forbidden\' for url '
                    "'https://notebook.google.com/'}") == "access"
    assert classify("Client error '401 Unauthorized' for url 'https://x/'") == "auth"
    assert classify("Client error '429 Too Many Requests' for url 'https://x/'") == "network"
    assert classify("Server error '503 Service Unavailable' for url 'https://x/'") == "network"


def test_google_403_raises_blocked_error():
    with FakeCLIEnv(blocked_403=True):
        try:
            nlm_client.NotebookLM().list_notebooks()
            raise AssertionError("expected a blocked error")
        except nlm_client.NotebookLMAuthError:
            raise AssertionError("403 misclassified as auth failure")
        except nlm_client.NotebookLMBlockedError as exc:
            assert exc.kind == "access"
            assert "403" in str(exc)
            assert "not retry automatically" in str(exc).lower()


def test_jobs_report_403_with_actionable_guidance():
    """End-to-end: a 403 push explains VPN/no-retry, never says 'not connected'."""
    from test_notebooklm_flow import FakeASR, _make_wav
    from app import settings as user_settings
    from app.jobs import DONE, JobStore

    with FakeCLIEnv(blocked_403=True, authenticated=True):
        user_settings.save(notebooklm_mode="auto")  # sync is off by default
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            out = Path(td)
            wav_path = out / "a.wav"
            _make_wav(wav_path)
            store = JobStore(FakeASR(), output_dir=out / "jobs")
            store.start()
            try:
                with open(wav_path, "rb") as fh:
                    job = store.submit("a.wav", fh)
                deadline = time.time() + 20
                while job.status not in (DONE, "error") and time.time() < deadline:
                    time.sleep(0.05)
                assert job.status == DONE, job.error
                assert job.nlm_state == "failed"
                lowered = job.nlm_message.lower()
                assert "403" in job.nlm_message
                assert "vpn" in lowered
                assert "not connected" not in lowered, job.nlm_message
                assert "session may be stale" in lowered
            finally:
                store.stop()


def test_profile_lock_gets_recovery_guidance():
    """A locked sign-in profile explains what to do instead of dying vaguely."""
    _reset_shared_login()
    with FakeCLIEnv(profile_lock=True):
        mgr = nlm_auth.NotebookLMLogin()
        started, _ = mgr.start()
        assert started is True
        assert _wait_state(mgr, {"failed"}) == "failed"
        lowered = mgr.message.lower()
        assert "locked" in lowered or "leftover" in lowered, mgr.message


# ------------------------------------------------- system-browser handling ---
@contextlib.contextmanager
def _patched_attr(obj, name, value):
    old = getattr(obj, name)
    setattr(obj, name, value)
    try:
        yield
    finally:
        setattr(obj, name, old)


def test_detect_system_browser_posix():
    """POSIX detection: which() hits -> chrome, then msedge; none -> None."""
    import shutil as shutil_mod

    original = shutil_mod.which
    try:
        shutil_mod.which = lambda name: (
            "/usr/bin/google-chrome-stable" if name == "google-chrome-stable" else None
        )
        assert nlm_auth._detect_system_browser() == ("chrome", "Google Chrome")

        shutil_mod.which = lambda name: (
            "/usr/bin/microsoft-edge-stable" if name == "microsoft-edge-stable" else None
        )
        assert nlm_auth._detect_system_browser() == ("msedge", "Microsoft Edge")

        shutil_mod.which = lambda name: None
        # On a host that actually has the macOS app bundles the detection may
        # still succeed; only assert the negative case when it cannot.
        if not any(os.path.isfile(p) for p in nlm_auth._MACOS_BROWSER_APPS.values()):
            assert nlm_auth._detect_system_browser() is None
    finally:
        shutil_mod.which = original


def test_detect_system_browser_windows():
    """Windows detection: standard install paths, chrome preferred over edge."""
    import types

    real_os = nlm_auth.os
    stub = types.SimpleNamespace(
        name="nt",
        path=types.SimpleNamespace(isfile=lambda p: False, join=os.path.join),
        environ={"LOCALAPPDATA": r"C:\Users\test\AppData\Local"},
    )
    nlm_auth.os = stub
    try:
        # Nothing installed.
        assert nlm_auth._detect_system_browser() is None

        # Edge installed -> msedge.
        edge_path = nlm_auth._windows_browser_paths("msedge")[0]
        stub.path = types.SimpleNamespace(
            isfile=lambda p: p == edge_path, join=os.path.join)
        assert nlm_auth._detect_system_browser() == ("msedge", "Microsoft Edge")

        # Both installed -> chrome wins (priority order).
        chrome_path = nlm_auth._windows_browser_paths("chrome")[0]
        stub.path = types.SimpleNamespace(
            isfile=lambda p: p in (chrome_path, edge_path), join=os.path.join)
        assert nlm_auth._detect_system_browser() == ("chrome", "Google Chrome")
    finally:
        nlm_auth.os = real_os

    # Path builder shape.
    assert any(p.endswith("chrome.exe") for p in nlm_auth._windows_browser_paths("chrome"))
    assert nlm_auth._windows_browser_paths("msedge")
    assert nlm_auth._windows_browser_paths("firefox") == ()


def test_system_browser_autodetect_is_used_for_login():
    """Default (empty) config signs in with the detected system browser."""
    _reset_shared_login()
    with FakeCLIEnv(login_sleep=0.2) as env, \
            _patched_config(NOTEBOOKLM_LOGIN_BROWSER=""), \
            _patched_attr(nlm_auth, "_detect_system_browser",
                          lambda: ("chrome", "Google Chrome")):
        mgr = nlm_auth.NotebookLMLogin()
        started, message = mgr.start()
        assert started is True
        assert "Google Chrome" in message, message
        assert _wait_state(mgr, {"success"}) == "success"
        login_calls = [a for a in env.invocations if a and a[0] == "login"]
        assert login_calls, "login was never invoked"
        argv = login_calls[0]
        assert "--browser" in argv
        assert argv[argv.index("--browser") + 1] == "chrome"


def test_no_system_browser_gives_guidance_not_a_download():
    """With no browser at all: clear guidance; NO silent Chromium download."""
    _reset_shared_login()
    with FakeCLIEnv(), _patched_config(NOTEBOOKLM_LOGIN_BROWSER=""), \
            _patched_attr(nlm_auth, "_detect_system_browser", lambda: None), \
            _patched_attr(nlm_auth, "_detect_cookie_browser", lambda: None):
        mgr = nlm_auth.NotebookLMLogin()
        started, message = mgr.start()
        assert started is False
        assert "Google Chrome" in message and "Microsoft Edge" in message
        # The session-import option for other browsers must be offered too.
        assert "Firefox" in message
        assert "NOTEBOOKLM_LOGIN_BROWSER=chromium" in message  # documented opt-in
        assert mgr.state == "idle"  # nothing was started


def test_google_block_is_reported_and_not_retried():
    """CAPTCHA / access-denied: clear message, explicit no-auto-retry."""
    _reset_shared_login()
    with FakeCLIEnv(login_block=True):
        mgr = nlm_auth.NotebookLMLogin()
        started, _ = mgr.start()
        assert started is True
        assert _wait_state(mgr, {"failed"}) == "failed"
        message = mgr.message
        assert "Google blocked" in message
        assert "not" in message.lower() and "retry" in message.lower()
        time.sleep(0.5)
        # No automatic retry: the state stays terminal.
        assert mgr.state == "failed"


def test_missing_system_browser_message():
    """Classifier turns 'browser not found' into install/opt-in guidance."""
    msg = nlm_auth._friendly_login_failure(
        "Error: Google Chrome not found. Install from: https://www.google.com/chrome",
        1,
    )
    assert "Install" in msg or "install" in msg
    assert "NOTEBOOKLM_LOGIN_BROWSER" in msg


# --------------------------------------------- any-browser session import ---
def test_explicit_cookie_browser_propagates():
    """An explicit non-channel browser name imports that browser's session."""
    _reset_shared_login()
    with FakeCLIEnv(login_sleep=0.2) as env, _patched_config(
        NOTEBOOKLM_LOGIN_BROWSER="firefox",
    ):
        mgr = nlm_auth.NotebookLMLogin()
        started, message = mgr.start()
        assert started is True
        assert "Firefox" in message
        assert "no login window" in message.lower()
        assert _wait_state(mgr, {"success"}) == "success"
        login_calls = [a for a in env.invocations if a and a[0] == "login"]
        assert login_calls, "login was never invoked"
        argv = login_calls[0]
        assert "--browser-cookies" in argv
        assert argv[argv.index("--browser-cookies") + 1] == "firefox"
        assert "--browser" not in argv


def test_auto_falls_back_to_cookie_import():
    """No Chrome/Edge -> import the Google session from another browser."""
    _reset_shared_login()
    with FakeCLIEnv(login_sleep=0.2) as env, \
            _patched_config(NOTEBOOKLM_LOGIN_BROWSER=""), \
            _patched_attr(nlm_auth, "_detect_system_browser", lambda: None), \
            _patched_attr(nlm_auth, "_detect_cookie_browser",
                          lambda: ("brave", "Brave")):
        mgr = nlm_auth.NotebookLMLogin()
        started, message = mgr.start()
        assert started is True
        assert "Brave" in message
        assert _wait_state(mgr, {"success"}) == "success"
        login_calls = [a for a in env.invocations if a and a[0] == "login"]
        assert login_calls
        argv = login_calls[0]
        assert "--browser-cookies" in argv
        assert argv[argv.index("--browser-cookies") + 1] == "brave"
        assert "--browser" not in argv


def test_cookie_browser_detection_priority():
    """Detection returns the first installed browser in table order."""
    import tempfile as _tf

    real_table = nlm_auth._COOKIE_BROWSER_TABLE
    with _tf.TemporaryDirectory() as td:
        first = os.path.join(td, "first-profile")
        second = os.path.join(td, "second-profile")
        os.makedirs(first)
        os.makedirs(second)
        fake_table = (
            ("zen", (), (first,), (first,)),        # installed, first in order
            ("brave", (), (second,), (second,)),    # installed, later
        )
        try:
            nlm_auth._COOKIE_BROWSER_TABLE = fake_table
            assert nlm_auth._detect_cookie_browser() == ("zen", "Zen")
            # With the first entry's directory gone, the next wins.
            os.rmdir(first)
            assert nlm_auth._detect_cookie_browser() == ("brave", "Brave")
        finally:
            nlm_auth._COOKIE_BROWSER_TABLE = real_table
    # The shipped table must prefer Firefox (the most reliable source:
    # plain SQLite on every OS, no App-Bound/Keychain encryption).
    assert nlm_auth._COOKIE_BROWSER_TABLE[0][0] == "firefox"


def test_cookie_import_failure_guidance():
    """Each session-import failure maps to actionable guidance."""
    _reset_shared_login()
    with FakeCLIEnv(cookie_no_google=True):
        mgr = nlm_auth.NotebookLMLogin()
        started, _ = mgr.start()
        assert started is True
        assert _wait_state(mgr, {"failed"}) == "failed"
        assert "sign in to google" in mgr.message.lower()

    _reset_shared_login()
    with FakeCLIEnv(cookie_locked=True):
        mgr = nlm_auth.NotebookLMLogin()
        mgr.start()
        assert _wait_state(mgr, {"failed"}) == "failed"
        assert "close" in mgr.message.lower()

    _reset_shared_login()
    with FakeCLIEnv(rookie_missing=True):
        mgr = nlm_auth.NotebookLMLogin()
        mgr.start()
        assert _wait_state(mgr, {"failed"}) == "failed"
        assert "notebooklm-py[cookies]" in mgr.message


if __name__ == "__main__":
    failures = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"  [PASS] {name}")
            except Exception:
                failures += 1
                import traceback
                print(f"  [FAIL] {name}")
                traceback.print_exc()
    sys.exit(1 if failures else 0)
