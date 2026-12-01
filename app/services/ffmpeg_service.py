"""FFmpeg adapter.

All calls use argument lists (`subprocess.run([...])`) — never shell strings —
so no user text can become a command. Errors carry FFmpeg's own stderr tail.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

from . import job_service

INSTALL_HINT = "Install with Homebrew: brew install ffmpeg"


class FFmpegError(RuntimeError):
    """FFmpeg exited unsuccessfully or is missing."""


def _version(executable: str) -> str | None:
    try:
        result = subprocess.run(
            [executable, "-version"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    first_line = (result.stdout or "").splitlines()
    return first_line[0].strip() if first_line else None


def binary(name: str) -> str | None:
    return shutil.which(name)


def status() -> dict:
    ffmpeg = binary("ffmpeg")
    ffprobe = binary("ffprobe")
    available = bool(ffmpeg and ffprobe)
    detail = (
        f"ffmpeg found at {ffmpeg}"
        if available
        else "ffmpeg/ffprobe not found. " + INSTALL_HINT
    )
    return {
        "id": "ffmpeg",
        "name": "FFmpeg (assembly and export)",
        "available": available,
        "path": ffmpeg,
        "ffprobe_path": ffprobe,
        "version": _version(ffmpeg) if ffmpeg else None,
        "detail": detail,
    }


def run(args: list[str], timeout: float = 180.0) -> subprocess.CompletedProcess:
    """Run FFmpeg with an argument list and raise a readable error on failure."""
    executable = binary("ffmpeg")
    if not executable:
        raise FFmpegError("FFmpeg is not installed. " + INSTALL_HINT)
    try:
        result = job_service.run_process(
            [executable, "-hide_banner", "-nostdin", *args],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired as exc:
        raise FFmpegError(f"FFmpeg timed out after {timeout:.0f}s.") from exc
    except OSError as exc:
        raise FFmpegError(f"Could not start FFmpeg: {exc}") from exc

    if result.returncode != 0:
        tail = (result.stderr or "").strip().splitlines()[-6:]
        raise FFmpegError("FFmpeg failed:\n" + "\n".join(tail))
    return result


def probe(path: Path) -> dict:
    """Return width, height, duration and codec info for a media file."""
    executable = binary("ffprobe")
    if not executable:
        raise FFmpegError("ffprobe is not installed. " + INSTALL_HINT)
    result = subprocess.run(
        [
            executable,
            "-v",
            "error",
            "-print_format",
            "json",
            "-show_format",
            "-show_streams",
            str(path),
        ],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    if result.returncode != 0:
        raise FFmpegError(f"ffprobe could not read {path.name}: {result.stderr.strip()[:200]}")
    data = json.loads(result.stdout or "{}")
    streams = data.get("streams", [])
    video = next((s for s in streams if s.get("codec_type") == "video"), {})
    audio = next((s for s in streams if s.get("codec_type") == "audio"), {})
    subtitles = next((s for s in streams if s.get("codec_type") == "subtitle"), {})
    duration = data.get("format", {}).get("duration")
    return {
        "width": video.get("width"),
        "height": video.get("height"),
        "video_codec": video.get("codec_name"),
        "audio_codec": audio.get("codec_name"),
        "duration_sec": round(float(duration), 3) if duration else None,
        "has_audio": bool(audio),
        "subtitle_codec": subtitles.get("codec_name"),
    }


def audio_levels(path: Path) -> dict:
    """Mean and peak loudness in dBFS (None when the file is silent or unreadable)."""
    result = run(["-i", str(path), "-af", "volumedetect", "-f", "null", "-"], timeout=180)
    mean_db = None
    max_db = None
    for line in (result.stderr or "").splitlines():
        if "mean_volume:" in line:
            try:
                mean_db = float(line.split("mean_volume:")[1].split("dB")[0].strip())
            except ValueError:
                mean_db = None
        elif "max_volume:" in line:
            try:
                max_db = float(line.split("max_volume:")[1].split("dB")[0].strip())
            except ValueError:
                max_db = None
    return {"mean_db": mean_db, "max_db": max_db}


def frame_size(aspect_ratio: str) -> tuple[int, int]:
    """Output resolution for a project aspect ratio (kept even for H.264)."""
    return (1080, 1920) if aspect_ratio == "9:16" else (1920, 1080)
