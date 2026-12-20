"""Shared test fixture: a fake ``notebooklm`` CLI.

The stand-in executable simulates the real CLI's JSON outputs (auth check,
list, create, use, source add, auth logout, login) so the whole connection
flow can be tested without a Google account or network access. Behaviour is
controlled by a JSON state file pointed at by NLM_FAKE_STATE.

Optional instrumentation (all off by default):
  NLM_FAKE_ARGS            file path — every invocation appends its argv as one
                           JSON line (for flag-propagation assertions)
  NLM_FAKE_CHILD_PID_FILE  file path — when ``spawn_child`` is set, the login
                           invocation writes the pid of a long-lived child
                           process (for process-tree-kill assertions)

State flags (all optional, default false/0):
  authenticated            session currently valid (auth check / data commands)
  no_current               ``source add`` fails as if no notebook is selected
  no_json                  auth check prints the legacy table, not JSON
  fail_login               login exits 1 with a playwright-style error
  login_sleep              seconds login simulates before finishing (default 0.3)
  network_error            data commands (list/create/use/source/ask/...) fail
                           with a DNS-style network error on stderr
  auth_check_hang          ``auth check`` never answers (hangs) — verification
                           is unavailable; the app must not call that a failure
  install_hang             login prints the first-use Chromium download notice
                           and then hangs (timeout during browser preparation)
  save_then_hang           login saves the session, prints the saved message,
                           then hangs (post-login step stuck; app must verify
                           on timeout)
  hang_no_save             login hangs without ever saving a session
  login_no_save            login exits 0 claiming success but saves nothing
                           (app must NOT report success without verification)
  spawn_child              login spawns a long-lived child process and records
                           its pid (process-tree kill test)
  profile_lock             login exits 1 with a "profile in use" (SingletonLock)
                           error
  login_block              login exits 1 with a Google "security checkpoint /
                           unusual traffic (captcha)" block message
  cookie_no_google         session import exits 1: no Google session in the
                           chosen browser
  cookie_locked            session import exits 1: browser cookie database
                           locked (browser running)
  rookie_missing           session import exits 1: the [cookies] extra is
                           missing
  blocked_403              data commands fail with the real CLI's JSON error
                           envelope for a Google "403 Forbidden" refusal
"""
from __future__ import annotations

import json
import os
import stat
import tempfile
from pathlib import Path

FAKE_CLI = r'''#!/usr/bin/env python3
import json, os, sys, time
STATE = os.environ["NLM_FAKE_STATE"]
def load():
    with open(STATE) as f: return json.load(f)
def save(s):
    with open(STATE, "w") as f: json.dump(s, f)
def auth_error():
    print("Error: not logged in. Run 'notebooklm login' to authenticate.", file=sys.stderr)
    sys.exit(1)
args = sys.argv[1:]
st = load()

args_file = os.environ.get("NLM_FAKE_ARGS")
if args_file:
    with open(args_file, "a") as f:
        f.write(json.dumps(args) + "\n")

DATA_COMMANDS = ("list", "create", "use", "source", "ask", "generate", "download")
if st.get("network_error") and args and args[0] in DATA_COMMANDS:
    print("httpx.ConnectError: [Errno -3] Temporary failure in name resolution "
          "for 'notebook.google.com'", file=sys.stderr)
    sys.exit(1)
if st.get("blocked_403") and args and args[0] in DATA_COMMANDS:
    # Mirrors the real CLI's --json error envelope for a Google 403 refusal.
    print(json.dumps({
        "error": True,
        "code": "UNEXPECTED_ERROR",
        "message": "Unexpected error: Client error '403 Forbidden' for url "
                   "'https://notebook.google.com/'\nFor more information check: "
                   "https://developer.mozilla.org/en-US/docs/Web/HTTP/Status/403",
    }), file=sys.stderr)
    sys.exit(1)

if args[:2] == ["auth", "check"]:
    if st.get("auth_check_hang"):
        time.sleep(600)  # verification unavailable; caller's timeout must fire
        sys.exit(2)
    if st.get("no_json"):
        print("Auth | " + ("pass | ok" if st["authenticated"] else "fail | not authenticated"))
        sys.exit(0)
    if st["authenticated"]:
        print(json.dumps({"status": "ok", "account": "student@example.com",
                          "checks": {"storage_exists": True, "json_valid": True,
                                     "cookies_present": True, "sid_cookie": True,
                                     "token_fetch": True if "--test" in args else None}}))
    else:
        print(json.dumps({"status": "error", "account": None,
                          "checks": {"storage_exists": False},
                          "details": {"error": "Storage file not found"}}))
    sys.exit(0 if st["authenticated"] else 1)

if args[:2] == ["auth", "logout"]:
    st["authenticated"] = False
    save(st)
    print(json.dumps({"status": "ok"}))
    sys.exit(0)

if args[:1] == ["list"]:
    if not st["authenticated"]: auth_error()
    print(json.dumps({"notebooks": [
        {"id": "nb-1", "title": "Notebook 1"},
        {"id": "nb-2", "title": "Networks Lecture"},
    ]}))
    sys.exit(0)

if args[:1] == ["create"]:
    if not st["authenticated"]: auth_error()
    print(json.dumps({"id": "nb-new", "title": args[1]}))
    sys.exit(0)

if args[:1] == ["use"]:
    if not st["authenticated"]: auth_error()
    print("Using notebook " + args[1])
    sys.exit(0)

if args[:2] == ["source", "add"]:
    if not st["authenticated"]: auth_error()
    if st.get("no_current") and "-n" not in args:
        print("Error: No notebook selected. Use 'notebooklm use <id>' to set one.", file=sys.stderr)
        sys.exit(1)
    print(json.dumps({"id": "src-abc12345"}))
    sys.exit(0)

if args[:1] == ["login"]:
    # Mirror the real CLI's flag validation so app-side argv bugs surface in
    # tests (the real CLI rejects non-channel values for --browser).
    if "--browser" in args:
        _b = args[args.index("--browser") + 1]
        if _b not in ("chromium", "chrome", "msedge"):
            print(f"Error: Invalid value for '--browser': '{_b}' is not one of "
                  "'chromium', 'chrome', 'msedge'.", file=sys.stderr)
            sys.exit(2)
    if st.get("spawn_child"):
        import subprocess as _sp
        child = _sp.Popen([sys.executable, "-c", "import time; time.sleep(600)"])
        pid_file = os.environ.get("NLM_FAKE_CHILD_PID_FILE")
        if pid_file:
            with open(pid_file, "w") as f:
                f.write(str(child.pid))
    if st.get("profile_lock"):
        print("Error: Failed to launch chromium: The profile appears to be in use "
              "by another process (SingletonLock). Close the other instance.",
              file=sys.stderr)
        sys.exit(1)
    if st.get("login_block"):
        print("Error: Google sign-in blocked: Security checkpoint — unusual "
              "traffic detected from your network. (captcha)", file=sys.stderr)
        sys.exit(1)
    if st.get("cookie_no_google"):
        print("No valid Google authentication cookies found.")
        print("The selected browser has no signed-in Google session.")
        print("Sign in to Google in that browser and try again.", file=sys.stderr)
        sys.exit(1)
    if st.get("cookie_locked"):
        print("Could not read firefox cookies: browser database is locked.")
        print("Close your browser and try again.", file=sys.stderr)
        sys.exit(1)
    if st.get("rookie_missing"):
        print("ImportError: the 'rookie-cookies' package is not installed.", file=sys.stderr)
        print("Run: pip install \"notebooklm-py[cookies]\"", file=sys.stderr)
        sys.exit(1)
    time.sleep(float(st.get("login_sleep", 0.3)))
    if st.get("install_hang"):
        print("Chromium browser not installed. Installing now...")
        sys.stdout.flush()
        time.sleep(600)  # stuck first-use browser download
        sys.exit(0)
    if st.get("fail_login"):
        print("playwright error: Executable doesn't exist at chrome-headless-shell", file=sys.stderr)
        sys.exit(1)
    if st.get("save_then_hang"):
        st["authenticated"] = True
        save(st)
        print("Login detected.")
        print("Authentication saved to: fake-storage-state.json")
        sys.stdout.flush()
        time.sleep(600)  # stuck post-login step; the app must verify on timeout
        sys.exit(0)
    if st.get("hang_no_save"):
        print("Waiting for login (up to 300 seconds)...")
        sys.stdout.flush()
        time.sleep(600)  # no session; the app must report a timeout
        sys.exit(0)
    if st.get("login_no_save"):
        # Exits 0 and claims success, but no session exists. The app must
        # verify and refuse to report success.
        print("Login complete. Authentication saved.")
        sys.exit(0)
    st["authenticated"] = True
    save(st)
    print("Login complete. Authentication saved.")
    sys.exit(0)

if args[:1] == ["doctor"]:
    print("Auth | " + ("pass | ok" if st["authenticated"] else "fail | not authenticated"))
    sys.exit(0)

print("fake-cli: unknown command", file=sys.stderr)
sys.exit(2)
'''


class FakeCLIEnv:
    """Writes a fake notebooklm CLI + state file and redirects the client to it."""

    def __init__(self, *, args_file: str | None = None,
                 child_pid_file: str | None = None, **state):
        self._tmp = None
        self._initial = {}
        self._state = {"authenticated": False, "no_current": False,
                       "fail_login": False, "login_sleep": 0.3, "no_json": False,
                       "network_error": False, "auth_check_hang": False,
                       "install_hang": False,
                       "save_then_hang": False, "hang_no_save": False,
                       "login_no_save": False, "spawn_child": False,
                       "profile_lock": False, "login_block": False,
                       "cookie_no_google": False, "cookie_locked": False,
                       "rookie_missing": False, "blocked_403": False}
        self._state.update(state)
        self._args_file = args_file
        self._child_pid_file = child_pid_file

    def __enter__(self):
        import app.jobs as jobs_mod
        import app.notebooklm_auth as nlm_auth
        import app.notebooklm_client as nlm_client
        from app import config as app_config
        from app import settings as user_settings

        self._mods = (nlm_client, nlm_auth, jobs_mod)
        self._user_settings = user_settings
        self._tmp = tempfile.TemporaryDirectory()
        root = Path(self._tmp.name)
        self.state_path = root / "state.json"
        self.state_path.write_text(json.dumps(self._state), encoding="utf-8")

        cli_path = root / "notebooklm"
        cli_path.write_text(FAKE_CLI, encoding="utf-8")
        cli_path.chmod(cli_path.stat().st_mode | stat.S_IEXEC | stat.S_IXGRP | stat.S_IXOTH)

        self._args_path = Path(self._args_file) if self._args_file else root / "argv.jsonl"
        self._child_pid_path = (Path(self._child_pid_file) if self._child_pid_file
                                else root / "child.pid")

        os.environ["NLM_FAKE_STATE"] = str(self.state_path)
        os.environ["NLM_FAKE_ARGS"] = str(self._args_path)
        os.environ["NLM_FAKE_CHILD_PID_FILE"] = str(self._child_pid_path)
        self._env_keys_added = ("NLM_FAKE_ARGS", "NLM_FAKE_CHILD_PID_FILE")
        for mod in self._mods:
            self._initial[mod] = getattr(mod, "find_cli", None)
            mod.find_cli = lambda: str(cli_path)
        # Keep user settings out of the real output dir.
        self._initial["_settings_path"] = user_settings._PATH
        user_settings._PATH = root / "settings.json"
        # Pin the login browser: the fake CLI ignores --browser, and tests
        # must not depend on whether the host has a system browser installed.
        # (Browser auto-detection itself has dedicated tests.)
        self._initial["_config_browser"] = app_config.NOTEBOOKLM_LOGIN_BROWSER
        app_config.NOTEBOOKLM_LOGIN_BROWSER = "chromium"
        return self

    @property
    def invocations(self) -> list[list[str]]:
        """All fake-CLI invocations so far, as argv lists."""
        if not self._args_path.is_file():
            return []
        return [json.loads(line) for line in
                self._args_path.read_text(encoding="utf-8").splitlines() if line.strip()]

    @property
    def child_pid(self) -> int | None:
        try:
            return int(self._child_pid_path.read_text(encoding="utf-8").strip())
        except (OSError, ValueError):
            return None

    def __exit__(self, *exc):
        for mod in self._mods:
            if self._initial.get(mod) is not None:
                mod.find_cli = self._initial[mod]
        self._user_settings._PATH = self._initial["_settings_path"]
        from app import config as app_config
        app_config.NOTEBOOKLM_LOGIN_BROWSER = self._initial["_config_browser"]
        os.environ.pop("NLM_FAKE_STATE", None)
        for key in getattr(self, "_env_keys_added", ()):
            os.environ.pop(key, None)
        self._tmp.cleanup()

    def set_state(self, **kw):
        st = json.loads(self.state_path.read_text(encoding="utf-8"))
        st.update(kw)
        self.state_path.write_text(json.dumps(st), encoding="utf-8")
