#!/usr/bin/env python3
"""Probe an Open Notebook (lfnovo/open-notebook) instance and report its
integration surface.

Why this exists: Nemo-Note needs to send transcripts to an Open Notebook
instance over its HTTP API. This environment has no internet access, so the
API cannot be looked up here — this probe discovers it from the instance
itself instead of guessing.

Usage (any machine that can reach the instance, system Python is fine):

    python scripts/probe_open_notebook.py http://localhost:8501
    python scripts/probe_open_notebook.py https://notebook.example.com

The probe is READ-ONLY: it sends GET requests only and creates or modifies
nothing on the instance.

What the report shows:
  * which endpoints respond (and with what status),
  * which server/framework answers,
  * whether an OpenAPI spec is exposed (/openapi.json, /docs) — if yes,
    paste the whole report: it contains the exact endpoints Nemo-Note needs.

Paste the full output back to your developer to finish the integration.
"""
from __future__ import annotations

import json
import sys
import urllib.error
import urllib.request

# Read-only probes. /openapi.json and /docs are the jackpot: FastAPI-style
# servers expose the full API spec there, which removes all guessing.
PATHS = (
    "/",
    "/health",
    "/api/health",
    "/docs",
    "/openapi.json",
    "/api",
    "/api/",
    "/v1",
    "/sources",
    "/api/sources",
    "/notebooks",
    "/api/notebooks",
)

TIMEOUT_S = 6.0
PREVIEW_BYTES = 220


def _probe(base: str, path: str):
    """Return (status, content_type, server, body). Never raises.

    Bodies are capped at 2 MB so large specs (/openapi.json) parse fully;
    only the printed preview is truncated.
    """
    url = base.rstrip("/") + path
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "nemo-note-probe/1.0", "Accept": "*/*"},
    )
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT_S) as resp:
            body = resp.read(2_000_000)
            return (
                resp.status,
                resp.headers.get("Content-Type", "?"),
                resp.headers.get("Server", "?"),
                body,
            )
    except urllib.error.HTTPError as exc:
        try:
            body = exc.read(PREVIEW_BYTES)
        except Exception:
            body = b""
        ctype = exc.headers.get("Content-Type", "?") if exc.headers else "?"
        return exc.code, ctype, "?", body
    except Exception as exc:  # connection refused, DNS, timeout, ...
        return None, type(exc).__name__, str(exc)[:90], b""


def _preview(body: bytes, content_type: str) -> str:
    if not body:
        return ""
    text = body.decode("utf-8", errors="replace").replace("\r", " ").replace("\n", " ")
    text = " ".join(text.split())
    return text[:140]


def _summarize_openapi(body: bytes):
    """If the body is an OpenAPI spec, list its paths — the API map."""
    try:
        spec = json.loads(body.decode("utf-8", errors="replace"))
    except Exception:
        return None
    paths = spec.get("paths") if isinstance(spec, dict) else None
    if not isinstance(paths, dict) or not paths:
        return None
    lines = ["", "=== OPENAPI SPEC FOUND — endpoints the instance exposes ==="]
    for p in sorted(paths):
        methods = ",".join(sorted(m.upper() for m in paths[p] if m != "parameters"))
        lines.append(f"  {p}  [{methods}]")
    info = spec.get("info") or {}
    if isinstance(info, dict) and info.get("title"):
        lines.append(f"  (API title: {info.get('title')})")
    return "\n".join(lines)


def main() -> int:
    if len(sys.argv) < 2:
        print(__doc__)
        return 2
    base = sys.argv[1].strip()
    if "://" not in base:
        base = "http://" + base
    print(f"Probing {base}  (read-only GET requests, {TIMEOUT_S:.0f}s timeout each)")
    print("=" * 72)

    openapi_body = None
    any_response = False
    for path in PATHS:
        status, ctype, server, body = _probe(base, path)
        if status is None:
            print(f"  {path:<18} -> no answer ({server})")
            continue
        any_response = True
        flag = ""
        if path == "/openapi.json" and status == 200:
            openapi_body = body
            flag = "   <<< API SPEC"
        elif path == "/docs" and status == 200:
            flag = "   <<< interactive API docs exist"
        preview = _preview(body, ctype)
        print(f"  {path:<18} -> {status} {ctype[:40]:<40} server={server[:24]}{flag}")
        if preview:
            print(f"      {preview}")

    print("=" * 72)
    if openapi_body is not None:
        summary = _summarize_openapi(openapi_body)
        if summary:
            print(summary)
        else:
            print("/openapi.json responded but was not parsed as an OpenAPI spec.")
    if not any_response:
        print("Nothing answered. Check the URL, that the instance is running,")
        print("and that this machine can reach it (firewall/VPN).")
    else:
        print("")
        print("Next step: paste this ENTIRE report to your developer. If an")
        print("OpenAPI spec was found above, the integration can be built")
        print("exactly; otherwise the repo's README/API docs are needed.")
    return 0 if any_response else 1


if __name__ == "__main__":
    sys.exit(main())
