#!/usr/bin/env bash
# Start Nemo-Note (Linux / macOS). Uses .venv when present.
cd "$(dirname "$0")"
PROJECT_DIR="$(pwd)"
PORT="${RUN_PORT:-8000}"

# ---------------------------------------------------------------------------
# Restart safety: Nemo-Note is a single-user local app, so running the
# launcher again means "restart with the current code". A previous server
# still holding port $PORT would keep serving the OLD code, so stop it first.
# Only this project's own server processes are touched: the command line has
# to be the app launcher (python .../scripts/run.py or uvicorn app.main) AND
# (on Linux) the process has to be based in this project directory. Anything
# else is left alone — if a foreign process holds the port, uvicorn will
# report the address-in-use error as before.
# ---------------------------------------------------------------------------
OLD_PIDS="$( { pgrep -f 'scripts/run\.py$' 2>/dev/null; pgrep -f 'uvicorn app\.main' 2>/dev/null; } )"
MINE=""
for pid in $OLD_PIDS; do
  cwd="$(readlink -f "/proc/$pid/cwd" 2>/dev/null)"
  [[ -z "$cwd" || "$cwd" == "$PROJECT_DIR" ]] && MINE="$MINE $pid"
done
if [[ -n "$MINE" ]]; then
  echo "Restarting: stopping previous Nemo-Note instance(s):$MINE"
  kill $MINE 2>/dev/null || true
  # Wait up to ~5 s for port $PORT to be released, then force-kill leftovers.
  for _ in 1 2 3 4 5 6 7 8 9 10; do
    (exec 3<>"/dev/tcp/127.0.0.1/$PORT") 2>/dev/null || break
    sleep 0.5
  done
  kill -9 $MINE 2>/dev/null || true
fi

if [[ -x .venv/bin/python ]]; then
  exec .venv/bin/python scripts/run.py
fi
if [[ -x nemo-note/bin/python ]]; then
  exec nemo-note/bin/python scripts/run.py
fi
exec python3 scripts/run.py
