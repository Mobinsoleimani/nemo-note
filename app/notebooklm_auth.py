"""Management of the interactive `notebooklm login` browser flow.

Security model (important):
  * This app NEVER sees, asks for, or stores Google passwords. The official
    CLI opens Google's own sign-in page in a real browser window and saves the
    resulting session itself (~/.notebooklm). The student picks their Google
    account there.
  * This module only: starts that process, watches for completion, and then
    *verifies* the session via `notebooklm auth check` before reporting
    success. An exit code alone is never treated as "connected".

Reliability rules (each one is regression-tested in tests/test_notebooklm_reliability.py):
  * Every attempt gets a monotonically increasing epoch. A watcher thread may
    only mutate login state while its epoch is current, so a stale watcher
    (from a cancelled or timed-out attempt) can never overwrite a newer
    attempt's state — cancel → immediate retry is safe.
  * The process to wait on is passed to the watcher explicitly as an argument,
    never re-read from shared state when the thread happens to run.
  * The app's kill deadline is NOTEBOOKLM_LOGIN_TIMEOUT + NOTEBOOKLM_LOGIN_GRACE,
    which is always *after* the CLI's own --browser-timeout deadline (the CLI's
    clock starts later: interpreter start, Chromium preflight/install, and
    navigation retries all happen before its human wait begins). On timeout the
    saved session is verified before a failure is reported, so a sign-in that
    finished just before the deadline is never discarded.
  * Cancel/timeout kill the whole process tree (CLI + Playwright driver +
    Chromium) via a dedicated process group on POSIX / `taskkill /T /F` on
    Windows, so no orphaned browser holds the sign-in profile locked.
  * Success is only reported after `notebooklm auth check` verifies the saved
    session. If verification itself is unavailable, the attempt ends in the
    distinct "unverified" state instead of a false failure.
"""
from __future__ import annotations

import logging
import os
import re
import shutil
import signal
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import Optional
from urllib.parse import urlparse

from . import config
from .notebooklm_client import NotebookLM, NotebookLMError, find_cli

logger = logging.getLogger(__name__)

IDLE, RUNNING, SUCCESS, FAILED, TIMEOUT, CANCELLED, UNVERIFIED = (
    "idle", "running", "success", "failed", "timeout", "cancelled", "unverified",
)

# Browsers the pinned CLI (notebooklm-py 0.8.4) accepts for `login --browser`.
# "chrome"/"msedge" drive a browser ALREADY INSTALLED on the student's system
# (Playwright "channel" launch — no Chromium download). "chromium" is the
# bundled browser and downloads ~150 MB on first use; it is only used when
# the student explicitly opts in via NOTEBOOKLM_LOGIN_BROWSER.
LOGIN_BROWSERS = ("chromium", "chrome", "msedge")

_BROWSER_LABELS = {
    "chromium": "the bundled Chromium",
    "chrome": "Google Chrome",
    "msedge": "Microsoft Edge",
}

# System-browser detection, in priority order. Only presence is checked —
# nothing is launched, installed, or modified.
_SYSTEM_BROWSER_CHANNELS = (("chrome", "Google Chrome"), ("msedge", "Microsoft Edge"))

_POSIX_BROWSER_EXES = {
    "chrome": ("google-chrome", "google-chrome-stable", "google-chrome-beta"),
    "msedge": ("microsoft-edge", "microsoft-edge-stable", "microsoft-edge-beta"),
}

_MACOS_BROWSER_APPS = {
    "chrome": "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "msedge": "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
}


def _windows_browser_paths(channel: str) -> tuple[str, ...]:
    local_app_data = os.environ.get("LOCALAPPDATA", "")
    if channel == "chrome":
        paths = [
            r"C:\Program Files\Google\Chrome\Application\chrome.exe",
            r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        ]
        if local_app_data:
            paths.append(os.path.join(
                local_app_data, "Google", "Chrome", "Application", "chrome.exe"))
        return tuple(paths)
    if channel == "msedge":
        return (
            r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
            r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        )
    return ()


def _detect_system_browser() -> Optional[tuple[str, str]]:
    """Return ``(channel, label)`` of the first installed system browser.

    Checks Google Chrome first, then Microsoft Edge — the two channels the
    pinned CLI supports. Returns None when neither is installed; the caller
    then explains the options instead of silently downloading a browser.
    """
    for channel, label in _SYSTEM_BROWSER_CHANNELS:
        if os.name == "nt":
            if any(os.path.isfile(p) for p in _windows_browser_paths(channel)):
                return channel, label
        else:
            if any(shutil.which(name) for name in _POSIX_BROWSER_EXES[channel]):
                return channel, label
            app = _MACOS_BROWSER_APPS.get(channel)
            if app and os.path.isfile(app):
                return channel, label
    return None


# ---------------------------------------------------------------------------
# Session-import browsers — the "works with ANY browser" path.
#
# notebooklm-py 0.8.4 can only open a LOGIN WINDOW for the chromium/chrome/
# msedge channels. For every other installed browser the CLI's supported
# mechanism is `login --browser-cookies <browser>`: it reads the Google
# session directly from that browser's local profile (needs the
# notebooklm-py[cookies] extra; a plain local file read — nothing is
# uploaded anywhere). The browser must already be signed in to Google.
#
# Detection priority: Firefox first — its cookie store is plain SQLite and
# readable on every OS. Chrome/Edge are deliberately NOT import candidates:
# on modern Windows their cookie databases use App-Bound Encryption that no
# external process can read (the CLI itself recommends Firefox for this
# reason), and where Chrome/Edge exist the interactive window path covers
# them. Explicit NOTEBOOKLM_LOGIN_BROWSER values may still name any alias
# the CLI supports.
# ---------------------------------------------------------------------------
COOKIE_IMPORT_BROWSERS = (
    "arc", "brave", "chrome", "chromium", "edge", "firefox", "ie",
    "librewolf", "octo", "opera", "opera-gx", "safari", "vivaldi", "zen",
)

_COOKIE_BROWSER_LABELS = {
    "arc": "Arc", "brave": "Brave", "chrome": "Google Chrome",
    "chromium": "Chromium", "edge": "Microsoft Edge", "firefox": "Firefox",
    "ie": "Internet Explorer", "librewolf": "LibreWolf",
    "octo": "Octo Browser", "opera": "Opera", "opera-gx": "Opera GX",
    "safari": "Safari", "vivaldi": "Vivaldi", "zen": "Zen",
}

# (alias, executable names, POSIX home dirs / app bundles, Windows user dirs)
# in detection-priority order.
_COOKIE_BROWSER_TABLE: tuple[tuple[str, tuple[str, ...], tuple[str, ...], tuple[str, ...]], ...] = (
    ("firefox", ("firefox",),
     ("~/.mozilla/firefox",),
     (r"%LOCALAPPDATA%\Mozilla\Firefox\Profiles",
      r"%PROGRAMFILES%\Mozilla Firefox",
      r"%PROGRAMFILES(X86)%\Mozilla Firefox")),
    ("chromium", ("chromium", "chromium-browser"),
     ("~/.config/chromium", "/Applications/Chromium.app"),
     (r"%LOCALAPPDATA%\Chromium\User Data",)),
    ("brave", ("brave", "brave-browser"),
     ("~/.config/BraveSoftware/Brave-Browser", "/Applications/Brave Browser.app"),
     (r"%LOCALAPPDATA%\BraveSoftware\Brave-Browser\User Data",)),
    ("vivaldi", ("vivaldi",),
     ("~/.config/vivaldi", "/Applications/Vivaldi.app"),
     (r"%LOCALAPPDATA%\Vivaldi\User Data",)),
    ("opera", ("opera",),
     ("~/.config/opera", "/Applications/Opera.app"),
     (r"%APPDATA%\Opera Software\Opera Stable",)),
    ("librewolf", ("librewolf",),
     ("~/.config/librewolf", "/Applications/LibreWolf.app"),
     (r"%LOCALAPPDATA%\Librewolf\Profiles",)),
    ("zen", (), ("/Applications/Zen.app",), ()),
    ("arc", (), ("/Applications/Arc.app",), ()),
    ("safari", (), ("/Applications/Safari.app",), ()),
)


def _detect_cookie_browser() -> Optional[tuple[str, str]]:
    """Return ``(alias, label)`` of the first installed import-capable browser.

    Best-effort presence check only (executable on PATH, profile directory,
    or app bundle) — nothing is launched or read. When detection picks the
    wrong browser, or the import cannot read it, the CLI reports clearly and
    the app translates that into guidance; students can always name the
    browser explicitly via NOTEBOOKLM_LOGIN_BROWSER.
    """
    for alias, exes, posix_dirs, win_dirs in _COOKIE_BROWSER_TABLE:
        if any(shutil.which(exe) for exe in exes):
            return alias, _COOKIE_BROWSER_LABELS[alias]
        candidates = posix_dirs if os.name != "nt" else win_dirs
        for cand in candidates:
            path = os.path.expanduser(os.path.expandvars(cand))
            if os.path.isdir(path):
                return alias, _COOKIE_BROWSER_LABELS[alias]
    return None

# Defense in depth for anything shown to students or written to the log: the
# CLI redacts its own output, but we never forward secret-looking material.
_SECRET_LINE_RE = re.compile(
    r"(?i)\b(cookie|set-cookie|authorization|bearer|token|psidts|sid)\b\s*[:=]"
)
_LONG_SECRET_RE = re.compile(r"[A-Za-z0-9_+=\-]{32,}")

# Markers that mean the CLI was still preparing the sign-in browser (first-use
# Chromium download) when the watch deadline hit.
_INSTALL_MARKERS = ("installing now", "downloading", "fetching browsers", "playwright install")

# Markers that mean a previous sign-in browser still holds the profile lock.
_PROFILE_LOCK_MARKERS = (
    "singletonlock", "already in use", "in use by another",
    "already running", "profile appears to be",
)

# Google-side security blocks (CAPTCHA / access denied / unusual traffic).
# Product rule: surface these clearly and NEVER retry automatically —
# retrying a blocked sign-in only prolongs the block.
_GOOGLE_BLOCK_MARKERS = (
    "captcha", "unusual traffic", "access denied", "security checkpoint",
    "blocked your sign-in", "sign-in attempt was blocked",
)

# The chosen system browser could not be found or launched.
_SYSTEM_BROWSER_MARKERS = (
    "chrome not found", "edge not found", "browser not found",
    "install from:", "no supported browser",
)

# Browser problems the CLI reports when the sign-in browser cannot start.
_BROWSER_MARKERS = (
    "chromium", "playwright", "executable doesn't exist", "browser not installed",
    "headless shell", "browser was not installed", "failed to launch",
)


def _sanitize_output(text: str) -> str:
    """Redact secret-looking lines/tokens from CLI output before exposing it."""
    out_lines = []
    for line in (text or "").splitlines():
        if _SECRET_LINE_RE.search(line):
            out_lines.append("[redacted]")
            continue
        out_lines.append(_LONG_SECRET_RE.sub("[redacted]", line))
    return "\n".join(out_lines)


def _mask_proxy_url(value: str) -> str:
    """Render a proxy setting safely: never include any user:password part."""
    try:
        parsed = urlparse(value if "://" in value else "//" + value)
        host = parsed.hostname or ""
        if not host:
            return "[set]"
        port = f":{parsed.port}" if parsed.port else ""
        scheme = f"{parsed.scheme}://" if parsed.scheme else ""
        return f"{scheme}{host}{port}"
    except ValueError:
        return "[set]"


def _proxy_notice() -> str:
    """Student-facing note when proxy env vars are present (credentials masked).

    The CLI's Python HTTP calls honour HTTP_PROXY/HTTPS_PROXY/ALL_PROXY, but
    the sign-in *browser* uses the OS-level proxy settings and does not
    reliably read those env vars. Warn (without ever printing credentials) so
    a split-brain network route is visible instead of mysterious.
    """
    found = []
    seen = set()
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        value = os.environ.get(name) or os.environ.get(name.lower())
        if value and value.strip():
            masked = _mask_proxy_url(value.strip())
            if masked not in seen:
                seen.add(masked)
                found.append(f"{name}={masked}")
    if not found:
        return ""
    return (
        "Note: proxy setting(s) detected (" + ", ".join(found[:3]) + "). "
        "The CLI's network calls use them; the sign-in browser window uses "
        "your OS-level proxy/VPN settings instead. If the sign-in page does "
        "not load, enable your system proxy/VPN (a TUN-mode VPN covers all "
        "applications)."
    )


def _kill_tree(proc: Optional[subprocess.Popen]) -> None:
    """Kill the CLI *and everything it spawned* (Playwright driver, Chromium).

    POSIX: the CLI is started in its own session/process group, so killpg
    reaps the whole tree at once. Windows: `taskkill /T /F` walks the tree;
    a direct terminate is kept as a fallback. Always reaps afterwards to
    avoid a zombie and to make repeated cancels safe.
    """
    if proc is None:
        return
    if os.name == "posix":
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
        except (OSError, ProcessLookupError):
            try:
                proc.kill()
            except OSError:
                pass
    else:
        try:
            subprocess.run(
                ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                capture_output=True,
                timeout=15,
            )
        except (OSError, subprocess.TimeoutExpired):
            pass
        try:
            proc.kill()
        except OSError:
            pass
    try:
        proc.wait(timeout=10)
    except (subprocess.TimeoutExpired, OSError, ValueError):
        pass


def _verify_session() -> tuple[Optional[bool], dict]:
    """Check the locally saved session.

    Returns ``(True/False, info)`` when the check ran, or ``(None, {"error": …})``
    when verification itself was unavailable (CLI crash/timeout). ``None`` must
    never be translated into "login failed" — the sign-in may well have
    succeeded; the UI asks the student to re-check with "Test connection".
    """
    try:
        info = NotebookLM().auth_check(test=False)
        return bool(info.get("ok")), info
    except NotebookLMError as exc:
        return None, {"error": str(exc)}


def _timeout_message(tail: str) -> str:
    lowered = (tail or "").lower()
    if any(marker in lowered for marker in _INSTALL_MARKERS):
        return (
            "Login timed out while the sign-in browser was still being prepared "
            "(a first sign-in may download Chromium, ~150 MB). No session was "
            "saved. Please try again — the download usually finishes or resumes."
        )
    message = (
        "Login timed out and no valid session was found. "
        "The browser window was closed automatically."
    )
    if tail:
        message += f"\nCLI output (last part): ...{tail[-200:].strip()}"
    return message


def _friendly_login_failure(tail: str, rc: int) -> str:
    """Turn raw CLI output into an actionable message for students."""
    lowered = (tail or "").lower()
    if any(marker in lowered for marker in _GOOGLE_BLOCK_MARKERS):
        return (
            "Google blocked this sign-in attempt with a security check "
            "(CAPTCHA / access denied / unusual traffic). Nemo-Note will NOT "
            "retry automatically — retrying now would only prolong the block. "
            "Please wait a while and try again later, possibly from a "
            "different network. This is a Google-side restriction, not a "
            "Nemo-Note problem."
        )
    if "no valid google authentication cookies" in lowered:
        return (
            "No Google session was found in the selected browser. Open that "
            "browser, sign in to Google (for example at notebooklm.google.com), "
            "then try again. You can also name a different browser with "
            "NOTEBOOKLM_LOGIN_BROWSER (e.g. =firefox)."
        )
    if "browser database is locked" in lowered:
        return (
            "The selected browser is running and its session database is "
            "locked. Close that browser completely, then try again."
        )
    if "rookie" in lowered or "notebooklm-py[cookies]" in lowered:
        return (
            "The browser-session importer is missing. Re-run the setup script, "
            "or install it manually: <venv>/bin/python -m pip install "
            "\"notebooklm-py[cookies]\" (Windows: <venv>\\Scripts\\python.exe "
            "-m pip install \"notebooklm-py[cookies]\")."
        )
    if "unknown browser" in lowered or "unsupported browser" in lowered:
        return (
            "The installed CLI does not recognize this browser name. Check "
            "NOTEBOOKLM_LOGIN_BROWSER against the list in the README "
            "(sign-in window: chromium/chrome/msedge; session import: firefox, "
            "brave, edge, safari, arc, ...)."
        )
    if any(marker in lowered for marker in _PROFILE_LOCK_MARKERS):
        hint = (
            "The sign-in browser profile is still locked by a previous attempt. "
            "Close any leftover Nemo-Note/Chrome/Edge sign-in windows, wait a few "
            "seconds, and try again. If it persists, restart the app (this "
            "closes leftover sign-in processes)."
        )
        if tail:
            hint += f"\nCLI output (last part): ...{tail[-160:].strip()}"
        return hint
    if any(marker in lowered for marker in _SYSTEM_BROWSER_MARKERS):
        hint = (
            "The sign-in browser could not be found or launched. Install "
            "Google Chrome or Microsoft Edge and try again, or set "
            "NOTEBOOKLM_LOGIN_BROWSER to one of: chromium, chrome, msedge."
        )
        if tail:
            hint += f"\nCLI output (last part): ...{tail[-160:].strip()}"
        return hint
    if any(marker in lowered for marker in _BROWSER_MARKERS):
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


class NotebookLMLogin:
    """Tracks one interactive login attempt at a time."""

    def __init__(self) -> None:
        # RLock: cancel() holds the lock while calling _finish(), which
        # re-acquires it. Watcher threads never hold it across waits.
        self._lock = threading.RLock()
        self._proc: Optional[subprocess.Popen] = None
        self._log_path: Optional[Path] = None
        self._epoch = 0  # bumped on every start(); stale watchers are inert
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
            browser = config.NOTEBOOKLM_LOGIN_BROWSER
            cookie_browser = ""
            cookie_label = ""
            if browser:
                if browser in LOGIN_BROWSERS:
                    pass  # sign-in window channel (chromium/chrome/msedge)
                elif browser in COOKIE_IMPORT_BROWSERS:
                    # Any other browser the CLI supports: read the Google
                    # session from its local profile — no login window.
                    # Clear `browser` so argv uses --browser-cookies (the
                    # real CLI rejects non-channel values for --browser).
                    cookie_browser = browser
                    cookie_label = _COOKIE_BROWSER_LABELS.get(browser, browser)
                    browser = ""
                else:
                    return False, (
                        f"NOTEBOOKLM_LOGIN_BROWSER='{browser}' is not supported. "
                        f"Sign-in window: {', '.join(LOGIN_BROWSERS)}. "
                        f"Session import (any installed browser): "
                        f"{', '.join(COOKIE_IMPORT_BROWSERS)}."
                    )
            else:
                # Default: use a browser the student already has. First try
                # the sign-in window (Chrome/Edge); when neither is present,
                # fall back to importing the Google session from another
                # installed browser (Firefox, Brave, ...). Nemo-Note never
                # downloads a separate browser unless explicitly opted in.
                detected = _detect_system_browser()
                if detected is not None:
                    browser, _label = detected
                else:
                    detected_cookie = _detect_cookie_browser()
                    if detected_cookie is None:
                        return False, (
                            "No supported browser was found on this computer. "
                            "Nemo-Note can sign you in with any of these: "
                            "(1) Google Chrome or Microsoft Edge — install one "
                            "and try again; (2) your existing Google session from "
                            "another installed browser (Firefox, Brave, Chromium, "
                            "...) — sign in to Google in that browser and try "
                            "again, or name it with NOTEBOOKLM_LOGIN_BROWSER "
                            "(for example =firefox); (3) the bundled browser — a "
                            "one-time ~150 MB download: set "
                            "NOTEBOOKLM_LOGIN_BROWSER=chromium."
                        )
                    cookie_browser, cookie_label = detected_cookie
            timeout = max(1.0, float(config.NOTEBOOKLM_LOGIN_TIMEOUT))
            grace = max(0.0, float(config.NOTEBOOKLM_LOGIN_GRACE))

            self._epoch += 1
            epoch = self._epoch
            self._log_path = Path(tempfile.gettempdir()) / f"nemo-note-login-{os.getpid()}.log"
            argv = [cli, "login", "--browser-timeout", str(int(timeout))]
            if browser:
                argv += ["--browser", browser]
            elif cookie_browser:
                argv += ["--browser-cookies", cookie_browser]
            popen_kwargs: dict = {}
            if os.name == "posix":
                # Own session => own process group, so cancel/timeout can kill
                # the CLI together with the browser it spawned.
                popen_kwargs["start_new_session"] = True
            try:
                logfh = open(self._log_path, "w", encoding="utf-8", errors="replace")
                self._proc = subprocess.Popen(
                    argv,
                    stdout=logfh,
                    stderr=subprocess.STDOUT,
                    text=True,
                    **popen_kwargs,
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
            if cookie_browser:
                message = (
                    f"Reading your Google session from {cookie_label} — no login "
                    f"window needed. If you are not signed in to Google in "
                    f"{cookie_label} yet, open it, sign in there, and try again."
                )
            elif browser and browser != "chromium":
                message = (
                    f"A {_BROWSER_LABELS.get(browser, browser)} window was opened — "
                    "complete the Google sign-in there."
                )
            else:
                message = "A browser window was opened — complete the Google sign-in there."
            notice = _proxy_notice()
            if notice:
                message = f"{message} {notice}"
            self.message = message
            self.account = None
            self.started_at = time.time()
            self.finished_at = None
            # Pass the exact process (and the epoch) into the watcher — never
            # let the thread read them back from shared state later.
            thread = threading.Thread(
                target=self._watch,
                args=(self._proc, epoch, timeout, grace),
                daemon=True,
                name=f"nlm-login-watch-{epoch}",
            )
            thread.start()
            return True, self.message

    # ---------------------------------------------------------------- watcher --
    def _watch(self, proc: subprocess.Popen, epoch: int, timeout: float, grace: float) -> None:
        """Wait for ONE attempt. Mutates state only while `epoch` is current."""
        try:
            # timeout + grace: the CLI's own --browser-timeout deadline always
            # falls inside this window (its clock starts after ours).
            rc = proc.wait(timeout=timeout + grace)
        except subprocess.TimeoutExpired:
            _kill_tree(proc)
            if not self._owns(epoch) or self._state_is(CANCELLED):
                return  # a newer attempt (or a cancel) owns the state now
            # The CLI may have saved the session moments before the kill —
            # cookie capture, the storage write and post-login sync all run
            # inside its budget. Verify before declaring a timeout.
            verified, info = _verify_session()
            if verified is True:
                self._finish(
                    SUCCESS,
                    "Connected to NotebookLM (the sign-in finished as the wait expired).",
                    account=info.get("account"),
                    epoch=epoch,
                )
            else:
                self._finish(TIMEOUT, _timeout_message(_sanitize_output(self._read_log_tail())), epoch=epoch)
            return

        if not self._owns(epoch) or self._state_is(CANCELLED):
            return  # cancel() already recorded the outcome; do not overwrite it

        if rc == 0:
            # Verify the session — never claim success without checking.
            verified, info = _verify_session()
            if verified is True:
                self._finish(SUCCESS, "Connected to NotebookLM.", account=info.get("account"), epoch=epoch)
            elif verified is False:
                detail = (info.get("detail") or "").strip()
                self._finish(
                    FAILED,
                    f"The sign-in window closed, but no valid session was found. {detail}".strip(),
                    epoch=epoch,
                )
            else:
                # Verification itself was unavailable (CLI crash/timeout). The
                # sign-in process exited cleanly; do NOT report a failure —
                # ask the student to re-check via "Test connection".
                self._finish(
                    UNVERIFIED,
                    "Sign-in finished, but the saved session could not be verified "
                    "right now. Open Settings and press \"Test connection\" to re-check.",
                    epoch=epoch,
                )
            return

        tail = _sanitize_output(self._read_log_tail())
        self._finish(FAILED, _friendly_login_failure(tail, rc), epoch=epoch)

    def _owns(self, epoch: int) -> bool:
        with self._lock:
            return epoch == self._epoch

    def _state_is(self, state: str) -> bool:
        with self._lock:
            return self.state == state

    def _read_log_tail(self) -> str:
        if not self._log_path or not self._log_path.is_file():
            return ""
        try:
            text = self._log_path.read_text(encoding="utf-8", errors="replace").strip()
            return text[-400:]
        except OSError:
            return ""

    def _finish(self, state: str, message: str, account: Optional[str] = None,
                epoch: Optional[int] = None) -> None:
        with self._lock:
            if epoch is not None and epoch != self._epoch:
                # Stale attempt: a newer login owns the state — ignore us.
                logger.debug("ignoring stale login state update (%s)", state)
                return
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
            proc = self._proc
            # Kill the whole tree first (CLI + browser), then record the
            # outcome under the same lock so no watcher can interleave.
            _kill_tree(proc)
            self._finish(CANCELLED, "Login cancelled.")
            return True

    def shutdown(self) -> None:
        """Application shutdown: cancel any in-flight login so that no CLI or
        browser process outlives the app and blocks the next attempt."""
        self.cancel()


# Single shared instance used by the API layer.
LOGIN = NotebookLMLogin()
