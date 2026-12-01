"""SubRip subtitle generation.

Two timing sources:

- A scene voiced line by line uses each clip's real start/duration, so the
  subtitle appears exactly while that line is heard.
- A scene without line clips (whole-scene narration, uploads, or no audio)
  falls back to splitting its text evenly across the scene.

`line_timings` is ``{line_index: (offset_seconds, duration_seconds)}`` per scene,
always relative to that scene's start.
"""

from __future__ import annotations

import re

from ..models.story import Scene, StoryDocument


def timestamp(seconds: float) -> str:
    seconds = max(0.0, seconds)
    hours, remainder = divmod(int(seconds), 3600)
    minutes, secs = divmod(remainder, 60)
    millis = int(round((seconds - int(seconds)) * 1000))
    if millis == 1000:  # rounding carry
        secs += 1
        millis = 0
    return f"{hours:02d}:{minutes:02d}:{secs:02d},{millis:03d}"


def scene_lines(
    scene: Scene, document: StoryDocument, accepted: dict[int, str] | None = None
) -> list[str]:
    """Spoken subtitle lines; an accepted spoken draft replaces its line."""
    names = {character.id: character.name for character in document.characters}
    accepted = accepted or {}
    lines = []
    for index, line in enumerate(scene.dialogue):
        text = (accepted.get(index) or line.text).strip()
        if not text:
            continue
        speaker = names.get(line.character_id, "").strip()
        lines.append(f"{speaker}: {text}" if speaker else text)
    if scene.narration.strip():
        lines.append(scene.narration.strip())
    return lines


def scene_cues(
    scene: Scene,
    document: StoryDocument,
    start: float,
    duration: float,
    accepted: dict[int, str] | None = None,
) -> list[tuple[float, float, str]]:
    lines = scene_lines(scene, document, accepted)
    if not lines or duration <= 0:
        return []
    slot = duration / len(lines)
    cues = []
    for index, text in enumerate(lines):
        cue_start = start + index * slot
        cues.append((cue_start, cue_start + slot, text))
    return cues


def timed_cues(
    scene: Scene,
    document: StoryDocument,
    start: float,
    duration: float,
    line_timings: dict[int, tuple[float, float]],
    accepted: dict[int, str] | None = None,
) -> list[tuple[float, float, str]]:
    """Cues that follow the actual line takes; unvoiced lines are skipped.

    Subtitles use the same accepted spoken text that was voiced, so they match
    what the viewer hears rather than the unspoken screenplay line.
    """
    if duration <= 0:
        return []
    if not line_timings:
        return scene_cues(scene, document, start, duration, accepted)
    accepted = accepted or {}
    names = {character.id: character.name for character in document.characters}
    cues: list[tuple[float, float, str]] = []
    for index, line in enumerate(scene.dialogue):
        timing = line_timings.get(index)
        text = (accepted.get(index) or line.text).strip()
        if timing is None or not text:
            continue
        offset, length = timing
        cue_start = start + max(0.0, min(float(offset), duration))
        cue_end = min(start + duration, cue_start + max(0.15, float(length)))
        if cue_end <= cue_start:
            continue
        speaker = names.get(line.character_id, "").strip()
        cues.append(
            (cue_start, cue_end, f"{speaker}: {text}" if speaker else text)
        )
    return cues


def build_srt(cues: list[tuple[float, float, str]]) -> str:
    blocks = []
    for index, (start, end, text) in enumerate(cues, start=1):
        blocks.append(
            f"{index}\n{timestamp(start)} --> {timestamp(end)}\n{text.strip()}\n"
        )
    return "\n".join(blocks) + ("\n" if blocks else "")


def scene_srt(
    document: StoryDocument,
    scene: Scene,
    duration: float,
    line_timings: dict[int, tuple[float, float]] | None = None,
    start: float = 0.0,
    accepted: dict[int, str] | None = None,
) -> str:
    return build_srt(
        timed_cues(scene, document, start, duration, line_timings or {}, accepted)
    )


_TIME = re.compile(r"(\d{2}):(\d{2}):(\d{2}),(\d{3})")

_SRT_BLOCK = re.compile(
    r"(?ms)^\s*\d+\s*\n"
    r"(\d{2}):(\d{2}):(\d{2}),(\d{3})\s*-->\s*"
    r"(\d{2}):(\d{2}):(\d{2}),(\d{3})\s*\n"
    r"(.*?)(?=\n\s*\n|\Z)"
)


def parse_srt(text: str) -> list[dict]:
    """SRT text -> [{start, end, text}] in seconds, for the preview overlay."""
    cues: list[dict] = []
    for match in _SRT_BLOCK.finditer(text or ""):
        parts = [int(part) for part in match.groups()[:8]]
        body = " ".join(
            line.strip() for line in match.group(9).strip().splitlines() if line.strip()
        )
        if not body:
            continue
        start = parts[0] * 3600 + parts[1] * 60 + parts[2] + parts[3] / 1000
        end = parts[4] * 3600 + parts[5] * 60 + parts[6] + parts[7] / 1000
        cues.append({"start": round(start, 3), "end": round(end, 3), "text": body})
    return cues


def scene_srt_cues(
    text: str, start: float, duration: float
) -> list[tuple[float, float, str]]:
    """Cues from a hand-edited scene SRT, placed at the scene's real start.

    Edited cues are scene-local (the panel shows one scene); anything past the
    scene's measured length is dropped so it cannot leak into the next scene.
    """
    if duration <= 0:
        return []
    cues: list[tuple[float, float, str]] = []
    for cue in parse_srt(text):
        local_start = max(0.0, float(cue["start"]))
        local_end = min(float(cue["end"]), duration)
        if local_start >= duration or local_end <= local_start:
            continue
        cues.append((start + local_start, start + local_end, cue["text"]))
    return cues


def shift_srt(text: str, offset: float) -> str:
    """Move scene-local SRT timestamps onto the project timeline."""
    if not offset:
        return text

    def repl(match: re.Match[str]) -> str:
        hours, minutes, secs, millis = (int(part) for part in match.groups())
        total = hours * 3600 + minutes * 60 + secs + millis / 1000 + offset
        return timestamp(total)

    return _TIME.sub(repl, text)


def document_srt(
    document: StoryDocument,
    durations: dict[str, float],
    line_timings: dict[str, dict[int, tuple[float, float]]] | None = None,
    start_overrides: dict[str, float] | None = None,
    accepted_by_scene: dict[str, dict[int, str]] | None = None,
    edited_scene_srt: dict[str, str] | None = None,
) -> str:
    """Whole-film SRT.

    `start_overrides` gives the real start of each scene on the timeline, which
    differs from a plain sum once transitions overlap the cuts. A scene listed
    in `edited_scene_srt` uses that hand-edited SRT instead of regenerated cues.
    """
    cues: list[tuple[float, float, str]] = []
    offset = 0.0
    timings = line_timings or {}
    starts = start_overrides or {}
    accepted_map = accepted_by_scene or {}
    edited = edited_scene_srt or {}
    for scene in document.scenes:
        duration = max(0.1, durations.get(scene.id, 1.0))
        start = max(0.0, float(starts.get(scene.id, offset)))
        text = edited.get(scene.id)
        edited_cues = scene_srt_cues(text, start, duration) if text else []
        if edited_cues:
            cues.extend(edited_cues)
        else:
            cues.extend(
                timed_cues(
                    scene,
                    document,
                    start,
                    duration,
                    timings.get(scene.id) or {},
                    accepted_map.get(scene.id),
                )
            )
        offset = max(offset, start + duration)
    return build_srt(cues)


def looks_like_srt(text: str) -> bool:
    """Cheap structural check for user-edited subtitle text."""
    if "-->" not in text:
        return False
    for block in text.strip().split("\n\n"):
        lines = [line for line in block.strip().splitlines() if line.strip()]
        if len(lines) >= 2 and "-->" in lines[1]:
            return True
    return False
