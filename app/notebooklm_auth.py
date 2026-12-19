"""Management of the interactive `notebooklm login` browser flow.

Security model (important):
  * This app NEVER sees, asks for, or stores Google passwords. The official
    CLI opens Google's own sign-in page in a real browser window and saves the
    resulting session itself (~/.notebooklm). The student picks their Google
    account there.
  * This module only: starts that process, watches for completion, and then
    *verifies* the session via `notebooklm auth check` before reporting
    success. An exit code alone is never treated as "connected".
"""
from __future__ import annotations

import logging
import os
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import Optional

from . import config
from .notebooklm_client import NotebookLM, NotebookLMError, find_cli

logger = logging.getLogger(__name__)

IDLE, RUNNING, SUCCESS, FAILED, TIMEOUT, CANCELLED = (
    "idle", "running", "success", "failed", "timeout", "cancelled",
)


class NotebookLMLogin:
    """Tracks one interactive login attempt at a time."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._proc: Optional[subprocess.Popen] = None
        self._log_path: Optional[Path] = None
        self.state = IDLE
        self.message = ""
        self.account: Optional[str] = None
        self.started_at: Optional[float] = None
        self.finished_at: Optional[float] = None

    # ---------------------------------------------------------------- state --
    @property
    def running(self) -> bool:
        return self.state == RUNNING

    def status(self) -> dict:
        return {
            "state": self.state,
            "message": self.message,
            "account": self.account,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
        }

    # ------------------------------------------------------------- lifecycle --
    def start(self) -> tuple[bool, str]:
        """Launch the browser-based CLI login. Returns (started, message)."""
        with self._lock:
            if self.state == RUNNING:
                return False, "A login attempt is already running."
            cli = find_cli()
            if cli is None:
                return False, (
                    "notebooklm CLI not found. Install the NotebookLM extras "
                    "(requirements-notebooklm.txt) first."
                )
            timeout = config.NOTEBOOKLM_LOGIN_TIMEOUT
            self._log_path = Path(tempfile.gettempdir()) / f"nemo-note-login-{os.getpid()}.log"
            try:
                logfh = open(self._log_path, "w", encoding="utf-8", errors="replace")
                self._proc = subprocess.Popen(
                    [cli, "login", "--browser-timeout", str(int(timeout))],
                    stdout=logfh,
                    stderr=subprocess.STDOUT,
                    text=True,
                )
            except OSError as exc:
                self._proc = None
                return False, f"Could not start the login process: {exc}"
            # The child owns the file object now; close our reference.
            try:
                logfh.close()  # type: ignore[possibly-undefined]
            except Exception:
                pass

            self.state = RUNNING
            self.message = "A browser window was opened — complete the Google sign-in there."
            self.account = None
            self.started_at = time.time()
            self.finished_at = None
            thread = threading.Thread(target=self._watch, args=(timeout,), daemon=True)
            thread.start()
            return True, self.message

    def _watch(self, timeout: float) -> None:
        proc = self._proc
        if proc is None:  # pragma: no cover - defensive
            self._finish(FAILED, "Login process failed to start.")
            return
        try:
            rc = proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            proc.kill()
            if self.state != CANCELLED:
                self._finish(TIMEOUT, "Login timed out. The browser window was closed automatically.")
            return

        if self.state == CANCELLED:
            return  # cancel() already recorded the outcome; do not overwrite it

        if rc == 0:
            # Verify the session — never claim success without checking.
            try:
                info = NotebookLM().auth_check(test=False)
                if info.get("ok"):
                    self._finish(SUCCESS, "Connected to NotebookLM.", account=info.get("account"))
                else:
                    detail = info.get("detail") or ""
                    self._finish(
                        FAILED,
                        f"The sign-in window closed, but no valid session was found. {detail}".strip(),
                    )
            except NotebookLMError as exc:
                self._finish(FAILED, f"Login finished but the session could not be verified: {exc}")
            return

        tail = self._read_log_tail()
        self._finish(FAILED, _friendly_login_failure(tail, rc))

    def _read_log_tail(self) -> str:
        if not self._log_path or not self._log_path.is_file():
            return ""
        try:
            text = self._log_path.read_text(encoding="utf-8", errors="replace").strip()
            return text[-300:]
        except OSError:
            return ""

    def _finish(self, state: str, message: str, account: Optional[str] = None) -> None:
        self.state = state
        self.message = message
        if account is not None:
            self.account = account
        self.finished_at = time.time()
        logger.info("notebooklm login finished: %s (%s)", state, message[:120])

    def cancel(self) -> bool:
        with self._lock:
            if self.state != RUNNING or self._proc is None:
                return False
            try:
                self._proc.kill()
            except OSError:
                pass
            self._finish(CANCELLED, "Login cancelled.")
            return True


def _friendly_login_failure(tail: str, rc: int) -> str:
    """Turn raw CLI output into an actionable message for students."""
    lowered = (tail or "").lower()
    browser_markers = (
        "chromium", "playwright", "executable doesn't exist", "browser not installed",
        "headless shell", "browser was not installed",
    )
    if any(marker in lowered for marker in browser_markers):
        hint = (
            "The login browser could not start. It is downloaded once on first use — "
            "check your internet connection, or install it manually with: "
            "<venv>/bin/python -m playwright install chromium "
            "(Windows: <venv>\\Scripts\\python.exe -m playwright install chromium)."
        )
        if tail:
            hint += f"\nCLI output (last part): ...{tail[-160:].strip()}"
        return hint
    if tail:
        return tail[:300]
    return f"The login process exited with code {rc}. The sign-in window may have been closed."


# Single shared instance used by the API layer.
LOGIN = NotebookLMLogin()