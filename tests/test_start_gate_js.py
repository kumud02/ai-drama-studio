"""Run the Studio Start-gate regression in its JavaScript runtime.

The gate is client-side, so this one check executes the real `pipeline.js` in
Bun (the runtime shipped with the desktop app) instead of re-implementing it in
Python. Without Bun the check is skipped rather than pretending it ran.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
BUN = shutil.which(os.environ.get("FREEBUFF_BUN") or "bun")


@pytest.mark.skipif(not BUN, reason="Bun is required to run the Studio gate test")
def test_start_click_fetches_a_fresh_preflight():
    result = subprocess.run(
        [BUN, "test", str(ROOT / "tests/js/start_gate.test.js")],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, f"{result.stdout}\n{result.stderr}"
