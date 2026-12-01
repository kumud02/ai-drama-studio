"""Lip-sync engines.

Wav2Lip is run automatically when a checkout with checkpoints is installed: the
app mixes the scene's dialogue, calls `scripts/wav2lip_run.py` and registers the
synced clip, so lip-sync is no longer a manual-only step. Anything else is still
detected and handed off; no cloud lip-sync service is used and no package is
installed automatically.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

from . import job_service

HOME = Path.home()
WAV2LIP_RUNNER = Path(
    os.environ.get(
        "ADS_WAV2LIP_RUNNER",
        Path(__file__).resolve().parents[2] / "scripts" / "wav2lip_run.py",
    )
)
WAV2LIP_PYTHON = os.environ.get("ADS_WAV2LIP_PYTHON", "").strip()


class LipsyncError(RuntimeError):
    """The local lip-sync tool could not produce a clip."""


def _wav2lip_python() -> str:
    """Python that has Wav2Lip's requirements installed."""
    if WAV2LIP_PYTHON:
        return WAV2LIP_PYTHON
    for directory in WAV2LIP_DIRS:
        candidate = directory / ".venv" / "bin" / "python"
        if candidate.is_file():
            return str(candidate)
    return shutil.which("python3") or ""

# Places the open-source tools commonly live on a Mac. Detection only.
WAV2LIP_DIRS = (HOME / "Wav2Lip", HOME / "wav2lip", HOME / "tools" / "Wav2Lip")
SADTALKER_DIRS = (HOME / "SadTalker", HOME / "sadtalker")

MANUAL_INSTRUCTIONS = (
    "1. Take the approved clip for this scene and its narration audio.\n"
    "2. Lip-sync it with any local tool you have (Wav2Lip, SadTalker, an editor).\n"
    "3. Export an MP4 and import it here — it replaces the scene clip in the final render."
)


def _wav2lip() -> dict:
    python = _wav2lip_python()
    for directory in WAV2LIP_DIRS:
        script = directory / "inference.py"
        checkpoints = sorted((directory / "checkpoints").glob("*.pth")) if (
            directory / "checkpoints"
        ).is_dir() else []
        if script.is_file() and checkpoints:
            auto = bool(WAV2LIP_RUNNER.is_file() and python)
            return {
                "id": "wav2lip",
                "name": "Wav2Lip (local)",
                "available": True,
                "mode": "auto-run" if auto else "manual-command",
                "checkout": str(directory),
                "checkpoint": checkpoints[0].name,
                "python": python,
                "detail": (
                    "Runs automatically: the app mixes the scene's dialogue, syncs the "
                    "approved clip and registers the result."
                    if auto
                    else f"Found {directory}. Run it yourself; import the result."
                ),
                "instructions": (
                    f"python {script} --checkpoint_path {checkpoints[0]} "
                    "--face <clip.mp4> --audio <narration.wav> --outfile synced.mp4\n"
                    "Then import synced.mp4 here."
                ),
            }
    return {
        "id": "wav2lip",
        "name": "Wav2Lip (local)",
        "available": False,
        "mode": "not-installed",
        "detail": "No Wav2Lip checkout with checkpoints was found on this Mac.",
        "instructions": MANUAL_INSTRUCTIONS,
    }


def _sadtalker() -> dict:
    for directory in SADTALKER_DIRS:
        if (directory / "inference.py").is_file():
            venv_python = directory / ".venv" / "bin" / "python"
            python = str(venv_python) if venv_python.is_file() else "python"
            return {
                "id": "sadtalker",
                "name": "SadTalker (local)",
                "available": True,
                "mode": "manual-command",
                "detail": f"Found {directory}. Run it yourself; import the result.",
                "instructions": (
                    f"{python} {directory / 'inference.py'} --driven_audio <narration.wav> "
                    "--source_image <scene_image.png> --result_dir <dir>\n"
                    "Then import the generated MP4 here."
                ),
            }
    return {
        "id": "sadtalker",
        "name": "SadTalker (local)",
        "available": False,
        "mode": "not-installed",
        "detail": "SadTalker was not found on this Mac.",
        "instructions": MANUAL_INSTRUCTIONS,
    }


def _rhubarb() -> dict:
    binary = shutil.which("rhubarb") or shutil.which("Rhubarb")
    if not binary:
        local = HOME / ".local" / "bin" / "rhubarb"
        binary = str(local) if local.is_file() else None
    return {
        "id": "rhubarb",
        "name": "Rhubarb Lip Sync",
        "available": bool(binary),
        "mode": "visemes-only",
        "detail": (
            f"Found {binary}. Rhubarb outputs mouth-shape timings, not a video."
            if binary
            else "Rhubarb (viseme timings) is not installed."
        ),
        "instructions": (
            "Rhubarb produces viseme timings for animators; it does not render a clip. "
            "Use it if you animate a character elsewhere."
        ),
    }


def run_wav2lip(
    clip: Path,
    audio: Path,
    out_path: Path,
    *,
    timeout: float = 1800.0,
) -> dict:
    """Sync one clip with the installed Wav2Lip checkout.

    Raises `LipsyncError` when no engine is installed or the run produced no
    readable file; the caller keeps the original clip either way.
    """
    engine = _wav2lip()
    if not engine.get("available") or engine.get("mode") != "auto-run":
        raise LipsyncError(
            "Wav2Lip is not installed with checkpoints and a Python environment, "
            "so automatic lip-sync is unavailable."
        )
    python = engine.get("python") or _wav2lip_python()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        process = job_service.run_process(
            [
                python,
                str(WAV2LIP_RUNNER),
                "--checkout",
                engine["checkout"],
                "--face",
                str(clip),
                "--audio",
                str(audio),
                "--outfile",
                str(out_path),
            ],
            timeout=timeout,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
    except subprocess.TimeoutExpired as exc:
        out_path.unlink(missing_ok=True)
        raise LipsyncError("Wav2Lip did not finish within 30 minutes.") from exc
    except OSError as exc:
        raise LipsyncError(f"Could not start Wav2Lip: {exc}") from exc

    payload: dict = {}
    lines = [raw.strip() for raw in (process.stdout or "").splitlines() if raw.strip()]
    for line in reversed(lines):
        try:
            value = json.loads(line)
        except ValueError:
            continue
        if isinstance(value, dict):
            payload = value
            break
    if process.returncode != 0 or not payload.get("ok") or not out_path.is_file():
        detail = payload.get("error") or (process.stderr or "").strip()[-600:]
        out_path.unlink(missing_ok=True)
        raise LipsyncError("Wav2Lip failed: " + (detail or f"exit status {process.returncode}"))
    return {
        "provider": "wav2lip",
        "checkpoint": payload.get("checkpoint", engine.get("checkpoint", "")),
        "path": str(out_path),
    }


def providers() -> list[dict]:
    manual = {
        "id": "manual",
        "name": "Manual lip-sync handoff",
        "available": True,
        "mode": "manual-handoff",
        "detail": "Lip-sync the clip outside the app, then import the MP4.",
        "instructions": MANUAL_INSTRUCTIONS,
    }
    return [manual, _wav2lip(), _sadtalker(), _rhubarb()]
