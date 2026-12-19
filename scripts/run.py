#!/usr/bin/env python3
"""Start the Nemo-Note server and open the student UI in a browser.

Preflight checks give students a friendly error instead of a traceback:
missing model files or dependencies point them back at the setup script.
"""
from __future__ import annotations

import os
import sys
import threading
import webbrowser
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))


def main() -> None:
    from app import config

    missing = [
        p for p in (config.ENCODER_PATH, config.DECODER_PATH, config.JOINER_PATH, config.TOKENS_PATH)
        if not Path(p).is_file()
    ]
    if missing:
        sys.exit(
            "Model files missing:\n  " + "\n  ".join(missing)
            + f"\n\nRun first:  {sys.executable} scripts/download_models.py"
        )

    try:
        import fastapi  # noqa: F401
        import sherpa_onnx  # noqa: F401
        import soundfile  # noqa: F401
        import uvicorn  # noqa: F401
    except ImportError as exc:
        sys.exit(
            f"Missing dependency: {exc}\n"
            "Run the setup script first (scripts/setup.sh on Linux/macOS, scripts\\setup.bat on Windows)."
        )

    host = os.environ.get("RUN_HOST", config.HOST)
    port = int(os.environ.get("RUN_PORT", str(config.PORT)))
    display_host = "127.0.0.1" if host in ("0.0.0.0", "::") else host
    url = f"http://{display_host}:{port}"

    threading.Timer(1.5, lambda: webbrowser.open(url)).start()
    print(f"Nemo-Note: {url}   (Ctrl+C to stop)")
    uvicorn.run("app.main:app", host=host, port=port, log_level="info")


if __name__ == "__main__":
    main()