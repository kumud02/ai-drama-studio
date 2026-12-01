"""Background music and sound effects.

Both engines synthesize real audio locally with FFmpeg, so the whole mix
(music bed, per-scene SFX, dialogue, subtitles) can be built and heard before a
a real music model is connected. Nothing is downloaded or uploaded.

No user text ever reaches a shell or an FFmpeg expression: `style`/`kind` only
select a numeric root frequency and a fixed filter chain, and any other text is
stored as metadata.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

from ..config import Settings
from . import ffmpeg_service

SFX_KINDS = {
    "ambience": "Soft ambience / room tone",
    "whoosh": "Short transition whoosh",
    "impact": "Low impact hit",
}

# The synthesizer is a real local engine, not a placeholder: its output is
# audible and is used in every export. `mock` was its old id and still works so
# saved payloads and older assets keep rendering.
PROVIDER_ID = "pad-synth"
_ALIASES = {"", "mock", PROVIDER_ID}


def normalise_provider(value: str) -> str:
    text = (value or "").strip()
    return PROVIDER_ID if text in _ALIASES else text

# A natural-minor-ish set of roots, one per style hash.
_ROOTS = (196.00, 220.00, 246.94, 261.63, 293.66, 329.63, 349.23, 392.00)


class SoundError(RuntimeError):
    """Music or a sound effect could not be produced."""


def _available() -> bool:
    return bool(ffmpeg_service.binary("ffmpeg"))


def providers(settings: Settings | None = None) -> dict:
    available = _available()
    detail = (
        "Synthesised locally with FFmpeg; a stand-in for a real music model."
        if available
        else "FFmpeg is required to synthesise music."
    )
    return {
        "music_providers": [
            {
                "id": PROVIDER_ID,
                "name": "Local pad synth (FFmpeg)",
                "available": available,
                "detail": detail,
            }
        ],
        "sfx_providers": [
            {
                "id": PROVIDER_ID,
                "name": "Local effect synth (FFmpeg)",
                "available": available,
                "detail": detail,
            }
        ],
    }


def available_ids(kind: str) -> set[str]:
    entries = providers()[kind]
    return {item["id"] for item in entries if item["available"]}


def _root_frequency(style: str) -> float:
    digest = hashlib.sha256((style or "default").strip().lower().encode()).hexdigest()
    return _ROOTS[int(digest[:4], 16) % len(_ROOTS)]


def generate_music(out_path: Path, style: str, duration: float) -> dict:
    """A slow pad: three stacked sines, slow tremolo, fades in and out."""
    length = max(4.0, min(float(duration), 600.0))
    root = _root_frequency(style)
    expression = (
        f"0.09*sin(2*PI*{root:.2f}*t)*(0.6+0.4*sin(2*PI*0.2*t))"
        f"+0.05*sin(2*PI*{root * 1.5:.2f}*t)"
        f"+0.035*sin(2*PI*{root * 2:.2f}*t)"
    )
    fade_out = max(0.0, length - 2.5)
    chain = (
        "lowpass=f=3200,volume=0.9,"
        "afade=t=in:st=0:d=1.2,"
        f"afade=t=out:st={fade_out:.2f}:d={min(2.5, length / 3):.2f},"
        "aformat=channel_layouts=stereo"
    )
    out_path.parent.mkdir(parents=True, exist_ok=True)
    ffmpeg_service.run(
        [
            "-y",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            f"aevalsrc={expression}:s=48000:d={length:.2f}",
            "-af",
            chain,
            "-c:a",
            "pcm_s16le",
            str(out_path),
        ]
    )
    info = ffmpeg_service.probe(out_path)
    levels = ffmpeg_service.audio_levels(out_path)
    if not info.get("has_audio"):
        raise SoundError("The generated music has no audio track.")
    if levels["max_db"] is None or levels["max_db"] <= -60:
        raise SoundError("The generated music came out silent.")
    return {
        "provider": PROVIDER_ID,
        "duration_sec": info.get("duration_sec") or length,
        "mean_db": levels["mean_db"],
        "max_db": levels["max_db"],
        "root_hz": root,
    }


def generate_sfx(out_path: Path, kind: str, duration: float | None = None) -> dict:
    chosen = kind if kind in SFX_KINDS else "ambience"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    if chosen == "whoosh":
        length = float(duration or 1.0)
        inputs = [
            "-f",
            "lavfi",
            "-i",
            f"anoisesrc=color=white:amplitude=0.5:d={length:.2f}:r=48000",
        ]
        chain = (
            f"[0:a]highpass=f=500,lowpass=f=7000,volume=0.7,"
            f"afade=t=in:st=0:d={min(0.15, length / 4):.2f},"
            f"afade=t=out:st={max(0.1, length - 0.45):.2f}:d=0.45,"
            "aformat=channel_layouts=stereo[a]"
        )
    elif chosen == "impact":
        length = float(duration or 1.4)
        inputs = [
            "-f",
            "lavfi",
            "-i",
            f"aevalsrc=0.6*sin(2*PI*72*t)*exp(-7*t):s=48000:d={length:.2f}",
            "-f",
            "lavfi",
            "-i",
            f"anoisesrc=color=pink:amplitude=0.25:d={length:.2f}:r=48000",
        ]
        chain = (
            "[0:a]volume=1.0,afade=t=out:st=0:d=1.2[a0];"
            "[1:a]highpass=f=900,volume=0.35,afade=t=out:st=0.05:d=0.5[a1];"
            "[a0][a1]amix=inputs=2:duration=longest:normalize=0,"
            "aformat=channel_layouts=stereo[a]"
        )
    else:
        length = float(duration or 3.0)
        inputs = [
            "-f",
            "lavfi",
            "-i",
            f"anoisesrc=color=pink:amplitude=0.35:d={length:.2f}:r=48000",
        ]
        chain = (
            "[0:a]lowpass=f=1800,volume=0.6,"
            "afade=t=in:st=0:d=0.5,"
            f"afade=t=out:st={max(0.2, length - 0.8):.2f}:d=0.8,"
            "aformat=channel_layouts=stereo[a]"
        )

    ffmpeg_service.run(
        [
            "-y",
            "-loglevel",
            "error",
            *inputs,
            "-filter_complex",
            chain,
            "-map",
            "[a]",
            "-t",
            f"{length:.2f}",
            "-c:a",
            "pcm_s16le",
            str(out_path),
        ]
    )
    info = ffmpeg_service.probe(out_path)
    levels = ffmpeg_service.audio_levels(out_path)
    if not info.get("has_audio"):
        raise SoundError("The generated sound effect has no audio track.")
    if levels["max_db"] is None or levels["max_db"] <= -60:
        raise SoundError("The generated sound effect came out silent.")
    return {
        "provider": PROVIDER_ID,
        "kind": chosen,
        "duration_sec": info.get("duration_sec") or length,
        "mean_db": levels["mean_db"],
        "max_db": levels["max_db"],
    }
