"""Run a local Wav2Lip checkout on one clip.

The app calls this instead of asking the user to run Wav2Lip by hand: it finds
`inference.py` and a checkpoint in the checkout, runs the sync, and prints one
JSON line for the caller.

    python scripts/wav2lip_run.py --checkout ~/Wav2Lip \
        --face clip.mp4 --audio dialogue.wav --outfile synced.mp4
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path


def main() -> int:
    parser = argparse.ArgumentParser(description="Wav2Lip runner")
    parser.add_argument("--checkout", required=True)
    parser.add_argument("--face", required=True)
    parser.add_argument("--audio", required=True)
    parser.add_argument("--outfile", required=True)
    parser.add_argument("--pads", default="0 10 0 0")
    args = parser.parse_args()

    checkout = Path(args.checkout).expanduser()
    inference = checkout / "inference.py"
    checkpoints = sorted((checkout / "checkpoints").glob("*.pth")) if (
        checkout / "checkpoints"
    ).is_dir() else []
    if not inference.is_file() or not checkpoints:
        print(
            json.dumps(
                {
                    "ok": False,
                    "error": f"No usable Wav2Lip checkout at {checkout}",
                }
            ),
            flush=True,
        )
        return 2

    outfile = Path(args.outfile).expanduser()
    outfile.parent.mkdir(parents=True, exist_ok=True)
    command = [
        sys.executable,
        str(inference),
        "--checkpoint_path",
        str(checkpoints[0]),
        "--face",
        str(Path(args.face).expanduser()),
        "--audio",
        str(Path(args.audio).expanduser()),
        "--outfile",
        str(outfile),
        "--pads",
        *args.pads.split(),
    ]
    try:
        result = subprocess.run(
            command, cwd=str(checkout), capture_output=True, text=True, timeout=1800
        )
    except subprocess.TimeoutExpired:
        print(json.dumps({"ok": False, "error": "Wav2Lip timed out"}), flush=True)
        return 3

    if result.returncode != 0 or not outfile.is_file():
        tail = ((result.stderr or "") + (result.stdout or "")).strip()[-800:]
        print(
            json.dumps(
                {
                    "ok": False,
                    "error": tail or f"Wav2Lip exited with {result.returncode}",
                }
            ),
            flush=True,
        )
        return 4

    print(
        json.dumps(
            {"ok": True, "path": str(outfile), "checkpoint": checkpoints[0].name}
        ),
        flush=True,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
