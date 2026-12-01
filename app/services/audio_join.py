"""Join synthesised WAV chunks into one line take, with real silence between them.

VoiceStudio writes PCM WAV, so the chunks can be joined without re-encoding:
every chunk must share the first chunk's sample rate, channel count and sample
width. A mismatch raises instead of producing a broken file, and the caller
falls back to one take of the whole line.
"""

from __future__ import annotations

import wave
from pathlib import Path


class AudioJoinError(RuntimeError):
    """Chunks cannot be joined without re-encoding."""


def _silence(frame_count: int, sample_width: int, channels: int) -> bytes:
    if sample_width == 1:
        # 8-bit PCM WAV is unsigned: 128 is silence, not 0.
        return bytes([128]) * frame_count * channels
    return b"\x00" * frame_count * sample_width * channels


def join_wavs(paths: list[Path], pause_ms: int, out_path: Path) -> float:
    """Write `paths` back to back with `pause_ms` between them.

    Returns the duration in seconds. Raises `AudioJoinError` when a chunk is
    missing, empty or uses a different WAV format.
    """
    if not paths:
        raise AudioJoinError("There are no chunks to join.")
    for path in paths:
        if not path.exists() or path.stat().st_size <= 0:
            raise AudioJoinError(f"Missing chunk: {path.name}")

    with wave.open(str(paths[0]), "rb") as first:
        params = first.getparams()
    if params.nchannels < 1 or params.sampwidth < 1:
        raise AudioJoinError("The engine produced an unreadable WAV file.")

    pause_frames = max(0, round(params.framerate * max(0, int(pause_ms)) / 1000.0))
    silence = _silence(pause_frames, params.sampwidth, params.nchannels)
    total_frames = 0
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(out_path), "wb") as out:
        out.setnchannels(params.nchannels)
        out.setsampwidth(params.sampwidth)
        out.setframerate(params.framerate)
        for position, path in enumerate(paths):
            with wave.open(str(path), "rb") as source:
                if (
                    source.getnchannels() != params.nchannels
                    or source.getsampwidth() != params.sampwidth
                    or source.getframerate() != params.framerate
                ):
                    raise AudioJoinError(
                        f"{path.name} has a different WAV format from {paths[0].name}."
                    )
                frames = source.readframes(source.getnframes())
                total_frames += source.getnframes()
            out.writeframes(frames)
            if position < len(paths) - 1:
                out.writeframes(silence)
                total_frames += pause_frames
    return round(total_frames / float(params.framerate or 1), 3)
