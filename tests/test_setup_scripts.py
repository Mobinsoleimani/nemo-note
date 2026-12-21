"""Encoding & syntax guards for the launcher/setup scripts.

Why this file exists: Windows PowerShell 5.1 reads BOM-less ``.ps1`` files
with the local ANSI code page. A UTF-8 em dash (bytes E2 80 94) then decodes
to characters that include a quote-like glyph, the parser loses its string
state, and the whole script fails with::

    The string is missing the terminator: ".

...followed by cascading "missing closing '}'" errors. That is exactly how
``setup.bat`` broke for a Windows user who downloaded the project at the
commit that shipped ``setup.ps1`` with em dashes and no BOM. cmd.exe has
the same class of code-page sensitivity (a BOM before ``@echo off`` breaks
the first batch command the same way).

These tests pin the encoding contract of every shipped script so the bug
class can never come back:

  * ``scripts/setup.ps1`` : optional UTF-8 BOM, then PURE ASCII, CRLF endings
  * ``*.bat``             : pure ASCII, NO BOM, CRLF endings
  * ``requirements*.txt`` : pure ASCII (pip decodes UTF-8 fine, but zero
    surprises on any platform is cheaper than debugging code pages)
  * ``*.sh``              : LF-only endings + ``bash -n`` syntax check

Plus a small PowerShell-lexer simulation that verifies quotes and braces in
``setup.ps1`` are balanced outside strings/comments.
"""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

PS1_FILES = ("scripts/setup.ps1",)
BAT_FILES = ("run.bat", "setup.bat", "scripts/setup.bat")
REQ_FILES = ("requirements.txt", "requirements-dev.txt", "requirements-notebooklm.txt")
SH_FILES = ("run.sh", "setup.sh", "scripts/setup.sh")


def _read(rel: str) -> bytes:
    path = ROOT / rel
    assert path.is_file(), f"missing script: {rel}"
    return path.read_bytes()


def _strip_bom(data: bytes) -> bytes:
    return data[3:] if data.startswith(b"\xef\xbb\xbf") else data


def test_setup_ps1_encoding_contract():
    """PS 5.1 safety: optional BOM, then pure ASCII, CRLF everywhere."""
    for rel in PS1_FILES:
        data = _read(rel)
        body = _strip_bom(data)
        non_ascii = [b for b in body if b > 127]
        assert not non_ascii, (
            f"{rel}: non-ASCII bytes {non_ascii[:5]}... — Windows PowerShell 5.1 "
            "decodes BOM-less files with the ANSI code page and non-ASCII "
            "characters (em dashes, smart quotes, arrows) break its parser. "
            "Use plain ASCII (e.g. '--' instead of an em dash)."
        )
        lf = data.count(b"\n")
        crlf = data.count(b"\r\n")
        assert lf == crlf, f"{rel}: bare LF line endings found (want CRLF only)"


def test_setup_ps1_lexer_balanced():
    """Quotes/braces in setup.ps1 balance outside strings and comments."""
    for rel in PS1_FILES:
        text = _strip_bom(_read(rel)).decode("ascii")
        in_dq = False
        braces = 0
        i, n = 0, len(text)
        while i < n:
            c = text[i]
            if in_dq:
                if c == "`":
                    i += 2  # backtick escape
                    continue
                if c == '"':
                    in_dq = False
                i += 1
                continue
            if c == "#":
                while i < n and text[i] != "\n":
                    i += 1
                continue
            if c == "'":
                i += 1
                while i < n:
                    if text[i] == "'":
                        if i + 1 < n and text[i + 1] == "'":
                            i += 2
                            continue
                        break
                    i += 1
                i += 1
                continue
            if c == '"':
                in_dq = True
                i += 1
                continue
            if c == "{":
                braces += 1
            elif c == "}":
                braces -= 1
            i += 1
        assert not in_dq, f"{rel}: unterminated double-quoted string at EOF"
        assert braces == 0, f"{rel}: unbalanced braces (net {braces:+d})"


def test_batch_files_are_ascii_crlf_without_bom():
    """cmd.exe safety: no BOM (it breaks the first command), ASCII, CRLF."""
    for rel in BAT_FILES:
        data = _read(rel)
        assert not data.startswith(b"\xef\xbb\xbf"), (
            f"{rel}: a UTF-8 BOM before @echo off makes cmd.exe fail with "
            "'... is not recognized as an internal or external command'"
        )
        non_ascii = [b for b in data if b > 127]
        assert not non_ascii, f"{rel}: non-ASCII bytes {non_ascii[:5]}..."
        lf = data.count(b"\n")
        crlf = data.count(b"\r\n")
        assert lf == crlf, f"{rel}: bare LF line endings found (want CRLF only)"


def test_requirements_files_are_ascii():
    for rel in REQ_FILES:
        data = _read(rel)
        non_ascii = [b for b in data if b > 127]
        assert not non_ascii, (
            f"{rel}: keep requirements files pure ASCII so every platform's "
            f"pip finds non-ASCII bytes {non_ascii[:5]}"
        )


def test_shell_scripts_are_lf_and_valid_bash():
    for rel in SH_FILES:
        data = _read(rel)
        assert b"\r" not in data, f"{rel}: CR bytes found (shell scripts need LF)"
    bash = shutil.which("bash")
    if bash is None:
        return  # syntax check optional where bash is absent
    for rel in SH_FILES:
        result = subprocess.run(
            [bash, "-n", str(ROOT / rel)], capture_output=True, text=True, timeout=30,
        )
        assert result.returncode == 0, f"{rel}: bash syntax error:\n{result.stderr}"


if __name__ == "__main__":
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    failures = 0
    for name in sorted(vars()):
        if name.startswith("test_") and callable(globals()[name]):
            try:
                globals()[name]()
                print(f"  [PASS] {name}")
            except Exception as exc:  # noqa: BLE001
                failures += 1
                print(f"  [FAIL] {name}: {exc}")
    sys.exit(1 if failures else 0)
