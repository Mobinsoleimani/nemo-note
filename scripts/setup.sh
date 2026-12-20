#!/usr/bin/env bash
# Nemo-Note one-shot setup (Linux / macOS)
#
#   ./scripts/setup.sh                 # full setup incl. NotebookLM extras
#   ./scripts/setup.sh --no-notebooklm # core only (transcription works fine)
set -euo pipefail
cd "$(dirname "$0")/.."

PY="${PYTHON:-python3}"

python_ok() {
  command -v "$PY" >/dev/null 2>&1 && "$PY" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' 2>/dev/null
}

if ! python_ok; then
  echo "[!] Python 3.10+ was not found. This setup can install it for you (needs sudo)."
  read -r -p "    Install Python now? [Y/n] " ANSWER
  case "$ANSWER" in
    "" | [Yy] | [Yy][Ee][Ss])
      if command -v apt-get >/dev/null 2>&1; then
        sudo apt-get update && sudo apt-get install -y python3 python3-venv
      elif command -v dnf >/dev/null 2>&1; then
        sudo dnf install -y python3
      elif command -v pacman >/dev/null 2>&1; then
        sudo pacman -S --noconfirm python
      else
        echo "  [X] No known package manager found. Install Python 3.10+ manually:"
        echo "      https://www.python.org/downloads/  then re-run this script."
        exit 1
      fi
      ;;
    *)
      echo "  [X] Python 3.10+ is required. Install it (see README) and re-run this script."
      exit 1
      ;;
  esac
fi

python_ok || { echo "[X] Python 3.10+ is still not available. Install it and re-run setup."; exit 1; }

echo "==> Creating virtual environment (.venv) ..."
"$PY" -m venv .venv
VPY=".venv/bin/python"

echo "==> Installing core dependencies (sherpa-onnx ASR + web server) ..."
"$VPY" -m pip install --upgrade pip wheel >/dev/null
"$VPY" -m pip install -r requirements.txt

if [[ "${1:-}" != "--no-notebooklm" ]]; then
  echo "==> Installing NotebookLM extras (optional; skip with --no-notebooklm) ..."
  "$VPY" -m pip install -r requirements-notebooklm.txt \
    || echo "  [!] NotebookLM extras failed — the app still works; sync will be disabled."
  # Sign-in uses a browser already on the student's system: a Chrome/Edge
  # sign-in window, or — for any other installed browser (Firefox, Brave,
  # ...) — a one-time local import of that browser's Google session. No
  # browser is ever downloaded unless explicitly opted in
  # (NOTEBOOKLM_LOGIN_BROWSER=chromium).
  echo "  NotebookLM sign-in will use a browser already on this computer — no extra download needed."
fi

echo "==> Downloading Shenava ASR model (~140 MB) ..."
"$VPY" scripts/download_models.py

if ! command -v ffmpeg >/dev/null 2>&1; then
  echo "  [!] ffmpeg not found. WAV/MP3/FLAC/OGG work without it; for M4A/MP4/WebM install ffmpeg:"
  echo "      macOS:   brew install ffmpeg"
  echo "      Debian:  sudo apt install ffmpeg"
  echo "      Windows: winget install ffmpeg   (then use run.bat)"
fi

cat <<'EOF'

[OK] Setup complete!

   Start the app:    ./run.sh
   (Windows:         double-click run.bat)

   Optional: connect NotebookLM from the app's Settings panel,
   or run once in a terminal:  .venv/bin/notebooklm login
EOF