"""Run the Studio save-flow regression in its JavaScript runtime.

The save bar and the persist-before-generation guard are client-side, so this
check executes the real `story.js` in Bun. Without Bun it is skipped rather
than pretending it ran.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
BUN = shutil.which(os.environ.get("FREEBUFF_BUN") or "bun")


@pytest.mark.skipif(not BUN, reason="Bun is required to run the Studio save-flow test")
def test_save_flow_reveals_and_persists_edits():
    result = subprocess.run(
        [BUN, "test", str(ROOT / "tests/js/save_flow.test.js")],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, f"{result.stdout}\n{result.stderr}"
