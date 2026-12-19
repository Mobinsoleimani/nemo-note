#!/usr/bin/env python3
"""Download the Shenava-Koochik v1.5 ASR model (int8, for sherpa-onnx).

Idempotent: files that already exist are kept. Stdlib-only (urllib), so it can
run with any Python 3.8+ — no virtualenv required.

Usage:
    python scripts/download_models.py           # download whatever is missing
    python scripts/download_models.py --check   # only verify the model is present
"""
from __future__ import annotations

import argparse
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
MODEL_DIR = Path(os.environ.get("SHENAVA_MODEL_DIR", str(BASE_DIR / "nemo-dependency" / "shenava-koochik-v1.5")))

HF_REPO = "Reza2kn/Shenava-Koochik-v1.5-RNNT-sherpa-onnx"
BASE_URL = f"https://huggingface.co/{HF_REPO}/resolve/main"

# int8 set: ~3.5x smaller than fp32 and decoded byte-identically (per model card).
FILES = {
    "encoder.int8.onnx": 50 * 1024 * 1024,   # minimum plausible size
    "decoder.int8.onnx": 1 * 1024 * 1024,
    "joiner.int8.onnx": 500 * 1024,
    "tokens.txt": 1024,
}
# Tolerate small layout differences between repo revisions.
CANDIDATE_PATHS = ("", "onnx/", "int8/", "sherpa-onnx/")

USER_AGENT = "nemo-note-setup/1.0"


def candidate_urls(name: str):
    for sub in CANDIDATE_PATHS:
        yield f"{BASE_URL}/{sub}{name}"


def file_ok(path: Path, min_size: int) -> bool:
    return path.is_file() and path.stat().st_size >= min_size


def download(name: str, min_size: int) -> bool:
    dest = MODEL_DIR / name
    if file_ok(dest, min_size):
        print(f"  [OK] {name} already present ({dest.stat().st_size / 1e6:.1f} MB)")
        return True

    dest.parent.mkdir(parents=True, exist_ok=True)
    last_error: Exception | None = None
    for url in candidate_urls(name):
        tmp = dest.with_suffix(dest.suffix + ".part")
        for attempt in (1, 2):
            try:
                print(f"  [..] Downloading {name} (attempt {attempt}) ...")
                req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
                with urllib.request.urlopen(req, timeout=120) as resp, open(tmp, "wb") as out:
                    total = int(resp.headers.get("Content-Length") or 0)
                    done = 0
                    last_report = 0.0
                    while True:
                        chunk = resp.read(1024 * 256)
                        if not chunk:
                            break
                        out.write(chunk)
                        done += len(chunk)
                        now = time.time()
                        if total and now - last_report > 2:
                            last_report = now
                            print(f"      {done / 1e6:.0f}/{total / 1e6:.0f} MB ({done / total * 100:.0f}%)", flush=True)
                if tmp.stat().st_size < min_size:
                    raise IOError(f"downloaded file too small ({tmp.stat().st_size} bytes) — wrong path?")
                tmp.replace(dest)
                print(f"  [OK] {name} ({dest.stat().st_size / 1e6:.1f} MB)")
                return True
            except (urllib.error.HTTPError, urllib.error.URLError, IOError, OSError) as exc:
                last_error = exc
                tmp.unlink(missing_ok=True)
                if isinstance(exc, urllib.error.HTTPError) and exc.code == 404:
                    break  # try the next candidate path
                time.sleep(2 * attempt)
    print(f"  [X] could not download {name}: {last_error}")
    return False


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="only verify the model is present")
    args = parser.parse_args()

    print(f"Model directory: {MODEL_DIR}")
    if args.check:
        missing = [n for n, size in FILES.items() if not file_ok(MODEL_DIR / n, size)]
        if missing:
            print("MISSING: " + ", ".join(missing))
            return 1
        print("Model OK.")
        return 0

    ok = all(download(name, size) for name, size in FILES.items())
    if not ok:
        print(
            "\nDownload incomplete. Check your internet connection, or download manually from:\n"
            f"  https://huggingface.co/{HF_REPO}\n"
            f"and place the files in:\n  {MODEL_DIR}"
        )
        return 1
    print("\nModel ready. Start the app with ./run.sh (or run.bat on Windows).")
    return 0


if __name__ == "__main__":
    sys.exit(main())