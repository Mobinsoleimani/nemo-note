"""User-editable settings persisted as JSON inside OUTPUT_DIR.

The Settings panel in the UI writes here, so choices survive restarts.
Environment variables (config.py) provide the initial defaults for advanced
users; values changed in the UI take precedence over them.

Only non-sensitive preferences are stored (notebook id/title, sync mode).
Nothing about Google accounts or credentials is ever persisted here.
"""
from __future__ import annotations

import json
import logging
import threading
from typing import Any, Optional

from . import config

logger = logging.getLogger(__name__)

# RLock: save() calls load() while holding the lock.
_LOCK = threading.RLock()
_PATH = config.OUTPUT_DIR / "notebooklm_settings.json"

VALID_MODES = ("auto", "source", "off")

DEFAULTS: dict[str, Any] = {
    "notebooklm_mode": None,   # None -> fall back to config.NOTEBOOKLM_MODE
    "notebook_id": None,       # None -> use the CLI's current notebook / auto-create
    "notebook_title": None,
}


def _path():
    # Respect OUTPUT_DIR being recreated between imports (tests, unusual setups).
    config.OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    return _PATH


def load() -> dict:
    """Return the merged settings dict (defaults <- file)."""
    with _LOCK:
        data = dict(DEFAULTS)
        try:
            if _path().is_file():
                stored = json.loads(_path().read_text(encoding="utf-8"))
                if isinstance(stored, dict):
                    for key in DEFAULTS:
                        if key in stored:
                            data[key] = stored[key]
        except (OSError, json.JSONDecodeError) as exc:
            logger.warning("Could not read settings file (%s); using defaults.", exc)
        return data


def save(**values: Any) -> dict:
    """Persist a partial settings update; returns the full merged settings."""
    with _LOCK:
        data = load()
        for key, value in values.items():
            if key not in DEFAULTS:
                raise ValueError(f"Unknown setting: {key}")
            if key == "notebooklm_mode" and value is not None and value not in VALID_MODES:
                raise ValueError(f"notebooklm_mode must be one of {VALID_MODES}")
            data[key] = value
        try:
            _path().write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        except OSError as exc:
            logger.warning("Could not write settings file: %s", exc)
        return data


def effective_mode() -> str:
    """Sync mode: UI setting wins, else the env/default from config."""
    value = load().get("notebooklm_mode")
    return value if value in VALID_MODES else config.NOTEBOOKLM_MODE


def effective_notebook_id() -> Optional[str]:
    """Notebook the UI selected; else the env/default from config."""
    return load().get("notebook_id") or config.NOTEBOOKLM_NOTEBOOK_ID