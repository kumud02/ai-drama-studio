#!/usr/bin/env bash
# Start AI Drama Studio in the background (127.0.0.1 only) and verify it answers.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

PORT="${ADS_PORT:-8000}"

if [ ! -x .venv/bin/python ]; then
  echo "No .venv found. Run the one-time setup first:" >&2
  echo "  python3.13 -m venv .venv" >&2
  echo "  .venv/bin/python -m pip install -r requirements.txt" >&2
  exit 1
fi

if [ -f .server.pid ] && kill -0 "$(cat .server.pid)" 2>/dev/null; then
  echo "Already running (pid $(cat .server.pid)) → http://127.0.0.1:${PORT}"
  exit 0
fi

mkdir -p logs
LOG_FILE="$ROOT/logs/server.log"
# Keep the active log near 10 MB; the previous three live beside it.
bash "$ROOT/scripts/rotate_log.sh" "$LOG_FILE"
nohup .venv/bin/python -m uvicorn app.main:app \
  --host 127.0.0.1 --port "$PORT" >> "$LOG_FILE" 2>&1 &
SERVER_PID=$!
echo "$SERVER_PID" > .server.pid
# Rotate while the server keeps the log open; the watcher exits with it.
nohup bash "$ROOT/scripts/log_watch.sh" "$LOG_FILE" "$SERVER_PID" >/dev/null 2>&1 &

for _ in 1 2 3 4 5 6 7 8 9 10; do
  if curl -fsS "http://127.0.0.1:${PORT}/api/health" >/dev/null 2>&1; then
    echo "AI Drama Studio is running: http://127.0.0.1:${PORT}"
    echo "Logs: ${LOG_FILE}   Stop with: ./scripts/stop.sh"
    exit 0
  fi
  sleep 0.5
done

echo "Server did not answer on http://127.0.0.1:${PORT}. Last log lines:" >&2
tail -n 20 "$LOG_FILE" >&2 || true
exit 1
