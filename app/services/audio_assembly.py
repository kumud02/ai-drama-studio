"""Assemble a scene's approved line takes into one audio file.

The timeline offsets come from the fitted line layout, so the project's pause
profile is already part of them. Each take is trimmed, resampled to one format
and delayed to its start, then the inputs are summed without normalization
(lines never overlap by design, so summing is just placement).
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from ..config import Settings
from ..models.project import Project
from . import ffmpeg_service, media_service

SAMPLE_RATE = 48000
CHANNELS = "mono"


class AudioAssemblyError(RuntimeError):
    """The scene audio could not be assembled."""


def assemble_key(entries: list[dict], pause_ms: int, normalize: bool = False) -> str:
    """Cache key: takes, trims/offsets, pause and the loudness setting."""
    payload = {
        "pause_ms": int(pause_ms),
        "normalize": bool(normalize),
        "takes": [
            {
                "asset": entry.get("asset_id", ""),
                "offset": round(float(entry.get("offset") or 0.0), 3),
                "trim_start": round(float(entry.get("trim_start") or 0.0), 3),
                "trim_end": round(float(entry.get("trim_end") or 0.0), 3),
            }
            for entry in entries
        ],
    }
    blob = json.dumps(payload, sort_keys=True)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:12]


def assemble_scene(
    settings: Settings,
    project: Project,
    entries: list[dict],
    out_path: Path,
    normalize: bool = False,
) -> float:
    """Write one WAV for the scene and return its duration in seconds.

    `entries` carry an absolute `path`, `offset`, `trim_start` and `trim_end`.
    """
    if not entries:
        raise AudioAssemblyError("This scene has no approved dialogue takes.")
    if not ffmpeg_service.binary("ffmpeg"):
        raise AudioAssemblyError("FFmpeg is not installed.")

    # ffmpeg_service.run prepends the executable itself.
    args: list[str] = ["-y", "-loglevel", "error"]
    for entry in entries:
        path = Path(entry["path"])
        if not path.exists():
            raise AudioAssemblyError(f"Missing take: {path.name}")
        args += ["-i", str(path)]

    chains: list[str] = []
    labels: list[str] = []
    for index, entry in enumerate(entries):
        start = max(0.0, float(entry.get("trim_start") or 0.0))
        end = float(entry.get("trim_end") or 0.0)
        duration = float(entry.get("duration") or 0.0)
        if not end or (duration and end > duration):
            end = duration or end
        delay = max(0, round(float(entry.get("offset") or 0.0) * 1000))
        trim = f"atrim=start={start:.3f}"
        if end > start:
            trim += f":end={end:.3f}"
        chains.append(
            f"[{index}:a]{trim},asetpts=PTS-STARTPTS,"
            f"aresample={SAMPLE_RATE},"
            f"aformat=sample_fmts=s16:channel_layouts={CHANNELS},"
            f"adelay={delay}:all=1[a{index}]"
        )
        labels.append(f"[a{index}]")

    out_path.parent.mkdir(parents=True, exist_ok=True)
    filter_complex = ";".join(chains)
    mix = (
        ";"
        + "".join(labels)
        + f"amix=inputs={len(entries)}:duration=longest:"
        "dropout_transition=0:normalize=0"
    )
    if normalize:
        # One-pass EBU R128, applied to the assembled track only: the source
        # takes are never overwritten, and the flag is part of the cache key.
        filter_complex += mix + "[pre];[pre]loudnorm=I=-16:TP=-1.5:LRA=11[out]"
    else:
        filter_complex += mix + "[out]"
    args += [
        "-filter_complex",
        filter_complex,
        "-map",
        "[out]",
        "-c:a",
        "pcm_s16le",
        "-ar",
        str(SAMPLE_RATE),
        "-ac",
        "1",
        str(out_path),
    ]
    try:
        ffmpeg_service.run(args, timeout=300)
    except Exception as exc:  # noqa: BLE001 - surface a clear assembly error
        raise AudioAssemblyError(f"FFmpeg could not assemble the scene: {exc}") from exc
    if not out_path.exists() or out_path.stat().st_size <= 0:
        raise AudioAssemblyError("FFmpeg produced no scene audio.")
    probe = ffmpeg_service.probe(out_path)
    return float(probe.get("duration_sec") or 0.0)


def line_entries(
    settings: Settings, project: Project, assets: list[dict]
) -> list[dict]:
    """Turn stored line assets (with timeline settings) into assembly entries."""
    root = media_service.project_root(settings, project)
    entries: list[dict] = []
    for asset in sorted(
        assets, key=lambda item: int((item.get("settings") or {}).get("line_index", 0))
    ):
        options = asset.get("settings") or {}
        entries.append(
            {
                "asset_id": asset["id"],
                "path": root / asset["file_path"],
                "offset": float(options.get("offset") or 0.0),
                "trim_start": float(options.get("trim_start") or 0.0),
                "trim_end": float(options.get("trim_end") or 0.0),
                "duration": float(asset.get("duration_sec") or 0.0),
                "line_index": int(options.get("line_index", 0)),
            }
        )
    return entries
