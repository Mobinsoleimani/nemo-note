from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional, Sequence

BASE_DIR = Path(__file__).resolve().parent.parent
_CLI_CANDIDATES = (
    BASE_DIR / ".venv" / "bin" / "notebooklm",   # standard project venv
    BASE_DIR / ".venv" / "Scripts" / "notebooklm.exe",  # Windows venv
    BASE_DIR / "nemo-note" / "bin" / "notebooklm",      # legacy project venv
    Path.home() / ".local" / "bin" / "notebooklm",       # user install
)


class NotebookLMError(RuntimeError):
    """Raised when the notebooklm CLI fails or is not authenticated."""


class NotebookLMAuthError(NotebookLMError):
    """Raised specifically when the CLI exists but the user is not logged in."""


def find_cli() -> Optional[str]:
    """Return the notebooklm CLI path, or None when it is not installed."""
    for candidate in _CLI_CANDIDATES:
        if candidate.is_file():
            return str(candidate)
    return shutil.which("notebooklm")


def _find_cli() -> str:
    found = find_cli()
    if found:
        return found
    raise NotebookLMError(
        "notebooklm CLI not found. Install it in the project venv or add it to PATH."
    )


def _run(
    *args: str,
    timeout: float = 120.0,
    check: bool = True,
) -> str:
    cmd = [_find_cli(), *args]
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired as exc:
        raise NotebookLMError(f"notebooklm timed out after {timeout}s: {' '.join(args)}") from exc

    out = (proc.stdout or "").strip()
    err = (proc.stderr or "").strip()
    if check and proc.returncode != 0:
        message = err or out or f"exit code {proc.returncode}"
        lowered = message.lower()
        auth_markers = (
            "auth_required",
            "not authenticated",
            "not logged in",
            "auth not found",
            "notebooklm login",
        )
        if any(marker in lowered for marker in auth_markers):
            raise NotebookLMAuthError(
                f"Not logged in. Run first: {find_cli() or 'notebooklm'} login"
            )
        raise NotebookLMError(f"notebooklm {' '.join(args)} failed: {message}")
    return out


def _parse_json(raw: str) -> Any:
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return None


NOTES_PROMPT_FA = (
    # The app's UI is English, but the generated study notes must be in Persian
    # (the students' language). This prompt is content, not interface text, so
    # it intentionally stays Persian; NotebookLM's answer is saved as a note.
    "این متن، پیاده‌سازی خودکار گفتارِ یک کلاس دانشگاهی است. بر اساس همین متن، "
    "یک جزوه‌ی ساختاریافته به زبان فارسی تولید کن:\n"
    "۱. عنوان اصلی و خلاصه‌ای چند جمله‌ای\n"
    "۲. مباحث کلیدی، هر کدام با زیرعنوان جداگانه\n"
    "۳. تعریف اصطلاحات مهم\n"
    "۴. مثال‌هایی که در کلاس ارائه شده است\n"
    "۵. در پایان: نکات کلیدی برای مرور و ۵ سؤال مروری\n"
    "فقط از اطلاعات همین متن استفاده کن و از بیرون چیزی اضافه نکن."
)


@dataclass
class NotebookLM:
    """Thin synchronous wrapper around the notebooklm CLI."""

    notebook_id: str | None = None
    source_id: str | None = None

    def set_notebook(self, notebook_id: str) -> None:
        """Set the active notebook context inside the CLI itself."""
        _run("use", notebook_id)
        self.notebook_id = notebook_id

    def create_notebook(self, title: str, *, set_active: bool = False) -> str:
        """Create a notebook and remember its id."""
        args = ["create", title]
        if set_active:
            args.append("--use")
        out = _run(*args, "--json")
        data = _parse_json(out) or {}
        nested = data.get("notebook") or {}
        notebook_id = (
            data.get("active_notebook_id")
            or nested.get("id")
            or data.get("id")
            or data.get("notebook_id")
        )
        if not notebook_id:
            # Fallback: first hex-looking token in the plain output
            for token in out.replace('"', " ").split():
                if len(token) >= 8 and all(c in "0123456789abcdef-" for c in token.lower()):
                    notebook_id = token
                    break
        if not notebook_id:
            raise NotebookLMError(f"Could not parse notebook id from: {out!r}")
        self.notebook_id = notebook_id
        return notebook_id

    def _with_notebook(self) -> list[str]:
        return ["-n", self.notebook_id] if self.notebook_id else []

    def _add(self, args: Sequence[str]) -> str:
        from . import config

        out = _run(*args, timeout=config.NOTEBOOKLM_TIMEOUT)
        data = _parse_json(out) or {}
        source_id = (
            data.get("id")
            or data.get("source_id")
            or data.get("sourceId")
            or (data.get("source") or {}).get("id")
        )
        if not source_id:
            for token in out.replace('"', " ").split():
                if token.startswith("src") and len(token) >= 8:
                    source_id = token
                    break
        if not source_id:
            # The command itself succeeded; only the id format was unrecognized.
            source_id = "unknown"
        self.source_id = source_id
        return source_id

    def ask(
        self,
        question: str,
        *,
        save_as_note: bool = False,
        note_title: str | None = None,
        source_ids: Sequence[str] | None = None,
        prompt_file: str | Path | None = None,
    ) -> str:
        """Ask the notebook a question. Optionally persist the answer as a note."""
        args: list[str] = ["ask", *self._with_notebook()]
        for sid in source_ids or []:
            args += ["-s", sid]
        if prompt_file is not None:
            args += ["--prompt-file", str(prompt_file)]
        if save_as_note:
            args.append("--save-as-note")
            if note_title:
                args += ["-t", note_title]
        if prompt_file is None:
            args.append(question)
        return _run(*args, timeout=300.0)

    # ------------------------------------------------------- Nemo-Note API ---
    def auth_check(self, test: bool = False) -> dict:
        """Run ``notebooklm auth check [--test] --json`` and parse the result.

        ``test=False`` only inspects the locally saved session (works offline).
        ``test=True`` additionally verifies tokens against NotebookLM (needs
        network) — used by the explicit "test connection" action.

        Returns {"ok", "account", "detail", "status", "cli_found"}.
        """
        cli = find_cli()
        if cli is None:
            return {
                "ok": False, "account": None, "cli_found": False,
                "detail": "notebooklm CLI not found (install requirements-notebooklm.txt)",
            }
        args = ["auth", "check"]
        if test:
            args.append("--test")
        args.append("--json")
        out = _run(*args, check=False, timeout=60.0)
        data = _parse_json(out)
        if isinstance(data, dict) and "status" in data:
            status = str(data.get("status", "")).lower()
            ok = status in ("ok", "valid", "authenticated", "pass", "success")
            account = data.get("account")
            detail = ""
            if not ok:
                checks = data.get("checks") or {}
                details = data.get("details") or {}
                if not checks.get("storage_exists"):
                    detail = "No saved NotebookLM session on this computer."
                elif details.get("error"):
                    detail = str(details["error"])[:200]
                elif test and checks.get("token_fetch") is False:
                    detail = "Session file is valid, but NotebookLM could not be reached (network?)."
            return {"ok": ok, "account": account, "detail": detail, "status": status, "cli_found": True}

        # Legacy fallback: parse the `doctor` table when JSON is unavailable.
        doc = _run("doctor", check=False)
        authenticated: Optional[bool] = None
        for line in doc.splitlines():
            if "Auth" in line:
                low = line.lower()
                if "not authenticated" in low or "fail" in low:
                    authenticated = False
                elif "pass" in low:
                    authenticated = True
                break
        if authenticated is None:
            authenticated = bool(doc.strip()) and "not authenticated" not in doc.lower()
        return {
            "ok": bool(authenticated), "account": None, "cli_found": True,
            "detail": "" if authenticated else "No valid session found.",
        }

    def auth_info(self) -> dict:
        """CLI availability + auth state without raising (for the UI banner)."""
        res = self.auth_check(test=False)
        return {
            "cli_found": res.get("cli_found", False),
            "authenticated": bool(res.get("ok")),
            "account": res.get("account"),
            "detail": "" if res.get("ok") else (res.get("detail") or "Not connected."),
        }

    def list_notebooks(self) -> list[dict]:
        """List notebooks via ``list --json``; tolerant about the exact shape.

        Returns [{"id": ..., "title": ...}, ...]. Raises NotebookLMAuthError
        when not logged in, NotebookLMError on other failures.
        """
        out = _run("list", "--json", timeout=60.0)
        data = _parse_json(out)
        items = None
        if isinstance(data, list):
            items = data
        elif isinstance(data, dict):
            for key in ("notebooks", "items", "data", "results"):
                if isinstance(data.get(key), list):
                    items = data[key]
                    break
            if items is None and ("id" in data or "notebook_id" in data):
                items = [data]
        if items is None:
            raise NotebookLMError("Could not parse the notebook list output.")
        notebooks: list[dict] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            nb_id = item.get("id") or item.get("notebook_id") or item.get("key") or item.get("nb_id")
            if not nb_id:
                continue
            title = item.get("title") or item.get("name") or item.get("notebook_title") or "(untitled)"
            notebooks.append({"id": str(nb_id), "title": str(title)})
        return notebooks

    def disconnect(self) -> str:
        """Clear the saved NotebookLM session via ``auth logout``.

        This only removes the CLI's saved browser session — Google credentials
        are never touched by this application.
        """
        out = _run("auth", "logout", "--json", check=False, timeout=60.0)
        res = self.auth_check(test=False)
        if res.get("ok"):
            raise NotebookLMError(
                "The logout command ran but the session still verifies. "
                "Try again, or remove the ~/.notebooklm folder manually."
            )
        return (out or "").strip() or "Logged out."

    def add_transcript_file(
        self,
        path: str | Path,
        title: str,
        *,
        notebook_id: Optional[str] = None,
        allow_create: bool = True,
    ) -> tuple[str, Optional[str]]:
        """Upload a transcript file as a NotebookLM source.

        Uses ``notebook_id`` when given, otherwise the CLI's current notebook.
        If no notebook is active and ``allow_create`` is set, creates a fresh
        notebook for this lecture. Returns ``(source_id, notebook_id_or_None)``.
        """
        path = Path(path)
        if not path.is_file():
            raise NotebookLMError(f"File not found: {path}")

        def _do(nb: Optional[str]) -> str:
            args = ["source", "add", "--type", "file"]
            if nb:
                args += ["-n", nb]
            args += ["--title", title, "--json", str(path)]
            return self._add(args)

        try:
            return _do(notebook_id), notebook_id
        except NotebookLMAuthError:
            raise
        except NotebookLMError as exc:
            if not allow_create:
                raise
            lowered = str(exc).lower()
            create_markers = ("no notebook", "not found", "select", "current", "context")
            if not any(marker in lowered for marker in create_markers):
                raise  # unknown failure — don't create notebooks on a whim
            nb = self.create_notebook(title or "Nemo-Note", set_active=False)
            return _do(nb), nb

    def generate_notes(
        self,
        title: str,
        *,
        notebook_id: Optional[str] = None,
        prompt: str = NOTES_PROMPT_FA,
    ) -> str:
        """Ask the notebook for structured study notes; saves the answer as a note."""
        if notebook_id:
            self.notebook_id = notebook_id
        with tempfile.NamedTemporaryFile(
            "w", suffix=".txt", delete=False, encoding="utf-8"
        ) as fh:
            fh.write(prompt)
            prompt_path = fh.name
        try:
            return self.ask(
                "",
                save_as_note=True,
                note_title=f"Notes: {title}",
                prompt_file=prompt_path,
            )
        finally:
            Path(prompt_path).unlink(missing_ok=True)
