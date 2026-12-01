#!/usr/bin/env bash
# Stop the server started by scripts/start.sh (uses the recorded pid only).
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

if [ ! -f .server.pid ]; then
  echo "Not running (no .server.pid)."
  exit 0
fi

PID="$(cat .server.pid)"
if ! kill -0 "$PID" 2>/dev/null; then
  echo "Process $PID is gone; cleaning up."
  rm -f .server.pid
  exit 0
fi

kill "$PID"
for _ in 1 2 3 4 5 6 7 8 9 10; do
  if ! kill -0 "$PID" 2>/dev/null; then
    rm -f .server.pid
    echo "Stopped."
    exit 0
  fi
  sleep 0.3
done

echo "Process $PID did not exit; stopping it forcibly." >&2
kill -9 "$PID" 2>/dev/null || true
rm -f .server.pid
