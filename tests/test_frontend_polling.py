"""Frontend login-polling tests.

Two layers:
  1. Static invariants of ``app/static/app.js``: the polling code must keep
     the backoff / recovery / resume contract and must not contain the old
     "stop permanently after 3 failures" pattern.
  2. Functional test of the real app.js in a Node vm sandbox
     (``tests/frontend/login_polling.test.mjs``) — runs only when node is
     installed; otherwise it reports a skip. No browser or server involved.

Plain module-level functions so tests/run_all.py picks them up.
"""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
APP_JS = ROOT / "app" / "static" / "app.js"
NODE_TEST = Path(__file__).resolve().parent / "frontend" / "login_polling.test.mjs"


def _app_js() -> str:
    return APP_JS.read_text(encoding="utf-8")


def test_no_permanent_stop_after_failures():
    # The old code stopped polling forever after 3 consecutive failures.
    assert "loginFailures >= 3" not in _app_js()


def test_backoff_is_bounded_and_growing():
    src = _app_js()
    assert "loginPollDelay" in src
    assert "LOGIN_POLL_BASE_MS" in src
    assert "LOGIN_POLL_MAX_MS" in src
    assert "Math.pow(2" in src                     # exponential growth
    assert "Math.min(exp, LOGIN_POLL_MAX_MS)" in src  # capped


def test_running_login_is_resumed_and_deduplicated():
    # init() (page reload), openConnect(), and the 409-conflict path must all
    # watch a running login instead of starting duplicates.
    src = _app_js()
    assert src.count('state === "running"') >= 3
    assert "startLoginPolling()" in src


def test_polling_uses_a_clearable_timeout_chain():
    src = _app_js()
    assert "scheduleLoginPoll" in src
    assert "clearTimeout(state.loginPoll)" in src


def test_unverified_state_is_handled():
    assert '"unverified"' in _app_js()


def test_node_functional_polling_test():
    """Run the real app.js polling logic in a Node vm sandbox (if node exists)."""
    node = shutil.which("node")
    if node is None:
        print("  [SKIP] node not installed — functional frontend test skipped")
        return
    assert NODE_TEST.is_file(), f"missing {NODE_TEST}"
    result = subprocess.run(
        [node, str(NODE_TEST)], capture_output=True, text=True, timeout=120,
    )
    assert result.returncode == 0, (
        f"node frontend test failed:\n{result.stdout}\n{result.stderr}"
    )
