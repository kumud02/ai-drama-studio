#!/usr/bin/env bash
# Rotate a log while its server runs, then exit once the server is gone.
# Copy-truncate is used because the server keeps the file open (>> append).
# Usage: log_watch.sh <file> <pid> [max-bytes] [generations] [interval-seconds]
set -euo pipefail

FILE="${1:?usage: log_watch.sh <file> <pid> [max-bytes] [generations] [interval]}"
PID="${2:?usage: log_watch.sh <file> <pid> [max-bytes] [generations] [interval]}"
MAX="${3:-10485760}"
KEEP="${4:-3}"
INTERVAL="${5:-30}"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

while kill -0 "$PID" 2>/dev/null; do
  sleep "$INTERVAL"
  kill -0 "$PID" 2>/dev/null || break
  # A failed rotation must not stop future ones; the log simply keeps growing
  # until the next tick succeeds.
  bash "$HERE/rotate_log.sh" "$FILE" "$MAX" "$KEEP" --copy-truncate || true
done
