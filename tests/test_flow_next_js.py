"""Run the flow Next-action regression in its JavaScript runtime.

The button must follow the backend's `next_action`, not the next tab. This
check executes the real `flow.js` in Bun; without Bun it is skipped.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
BUN = shutil.which(os.environ.get("FREEBUFF_BUN") or "bun")


@pytest.mark.skipif(not BUN, reason="Bun is required to run the flow Next test")
def test_next_button_executes_the_backend_action():
    result = subprocess.run(
        [BUN, "test", str(ROOT / "tests/js/flow_next.test.js")],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, f"{result.stdout}\n{result.stderr}"
