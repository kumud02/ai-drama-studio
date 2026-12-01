#!/usr/bin/env bash
# Rotate a log file when it reaches a size: server.log -> .1, .1 -> .2, ...
# Usage: rotate_log.sh <file> [max-bytes] [generations] [--copy-truncate]
#   --copy-truncate copies the file and empties it instead of renaming it, so a
#   server that already holds the file open keeps appending (O_APPEND writes at
#   the new end of the file). Use the default rename before the server starts.
set -euo pipefail

FILE="${1:?usage: rotate_log.sh <file> [max-bytes] [generations] [--copy-truncate]}"
MAX="${2:-10485760}"
KEEP="${3:-3}"
MODE="rename"
if [ "${4:-}" = "--copy-truncate" ]; then
  MODE="copytruncate"
fi

[ -f "$FILE" ] || exit 0
SIZE="$(wc -c <"$FILE" | tr -d '[:space:]')"
[ "$SIZE" -ge "$MAX" ] || exit 0

rm -f "$FILE.$KEEP"
i=$((KEEP - 1))
while [ "$i" -ge 1 ]; do
  if [ -f "$FILE.$i" ]; then
    mv -f "$FILE.$i" "$FILE.$((i + 1))"
  fi
  i=$((i - 1))
done

if [ "$MODE" = "copytruncate" ]; then
  cp -f "$FILE" "$FILE.1"
  : >"$FILE"
else
  mv -f "$FILE" "$FILE.1"
fi
