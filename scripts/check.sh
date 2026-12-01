#!/usr/bin/env bash
# Run every check in one go: backend tests, JS interaction tests and lint.
# Every check runs even when an earlier one fails, and the exit status is
# non-zero if any of them failed.
set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

status=0

fail() {
  echo "FAILED: $1" >&2
  status=1
}

echo "==> pytest"
if [ -x .venv/bin/python ]; then
  .venv/bin/python -m pytest || fail "pytest"
else
  echo "No .venv found. Run the one-time setup first:" >&2
  echo "  python3.13 -m venv .venv" >&2
  echo "  .venv/bin/python -m pip install -r requirements.txt" >&2
  fail "pytest (no .venv)"
fi

echo "==> bun test tests/js"
if command -v bun >/dev/null 2>&1; then
  bun test tests/js || fail "bun test tests/js"
else
  echo "Bun is not installed; the JS interaction tests cannot run." >&2
  fail "bun test tests/js (bun missing)"
fi

echo "==> ruff check"
if [ -x .venv/bin/ruff ]; then
  .venv/bin/ruff check . || fail "ruff"
elif command -v ruff >/dev/null 2>&1; then
  ruff check . || fail "ruff"
else
  echo "ruff is not installed. Install it with:" >&2
  echo "  .venv/bin/python -m pip install -r requirements.txt" >&2
  fail "ruff (not installed)"
fi

if [ "$status" -eq 0 ]; then
  echo "All checks passed."
else
  echo "Some checks failed." >&2
fi
exit "$status"
