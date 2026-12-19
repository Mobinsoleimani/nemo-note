"""Shared test fixture: a fake ``notebooklm`` CLI.

The stand-in executable simulates the real CLI's JSON outputs (auth check,
list, create, use, source add, auth logout, login) so the whole connection
flow can be tested without a Google account or network access. Behaviour is
controlled by a JSON state file pointed at by NLM_FAKE_STATE.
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

if args[:2] == ["auth", "check"]:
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
    time.sleep(float(st.get("login_sleep", 0.3)))
    if st.get("fail_login"):
        print("playwright error: Executable doesn't exist at chrome-headless-shell", file=sys.stderr)
        sys.exit(1)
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

    def __init__(self, **state):
        self._tmp = None
        self._initial = {}
        self._state = {"authenticated": False, "no_current": False,
                       "fail_login": False, "login_sleep": 0.3, "no_json": False}
        self._state.update(state)

    def __enter__(self):
        import app.jobs as jobs_mod
        import app.notebooklm_auth as nlm_auth
        import app.notebooklm_client as nlm_client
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

        os.environ["NLM_FAKE_STATE"] = str(self.state_path)
        for mod in self._mods:
            self._initial[mod] = getattr(mod, "find_cli", None)
            mod.find_cli = lambda: str(cli_path)
        # Keep user settings out of the real output dir.
        self._initial["_settings_path"] = user_settings._PATH
        user_settings._PATH = root / "settings.json"
        return self

    def __exit__(self, *exc):
        for mod in self._mods:
            if self._initial.get(mod) is not None:
                mod.find_cli = self._initial[mod]
        self._user_settings._PATH = self._initial["_settings_path"]
        os.environ.pop("NLM_FAKE_STATE", None)
        self._tmp.cleanup()

    def set_state(self, **kw):
        st = json.loads(self.state_path.read_text(encoding="utf-8"))
        st.update(kw)
        self.state_path.write_text(json.dumps(st), encoding="utf-8")