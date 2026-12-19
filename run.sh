#!/usr/bin/env bash
# Start Nemo-Note (Linux / macOS). Uses .venv when present.
cd "$(dirname "$0")"
if [[ -x .venv/bin/python ]]; then
  exec .venv/bin/python scripts/run.py
fi
if [[ -x nemo-note/bin/python ]]; then
  exec nemo-note/bin/python scripts/run.py
fi
exec python3 scripts/run.py