"""Final assembly with FFmpeg.

approved clip per scene (in story order)
  + approved narration (padded/trimmed to the clip)
  + optional scene sound effect, mixed at the start of that scene
  + optional music bed under the whole video (looped, faded, ducked by level)
  + combined SRT
  -> one MP4 with H.264 video, AAC audio and a mov_text subtitle track.

Every FFmpeg call uses an argument list. Nothing here trusts user text as a
command; text only ever reaches FFmpeg as a file path or a file's contents.
"""

from __future__ import annotations

import wave

import shutil
import uuid
from pathlib import Path
from typing import Callable

from ..config import Settings
from ..database import utcnow
from ..models.project import Project
from ..models.story import Scene, StoryDocument
from . import (
    dialogue_drafts,
    ffmpeg_service,
    job_service,
    media_service,
    project_settings,
    sound_service,
    storage,
    subtitle_service,
)

LANGUAGE_TAGS = {"ne": "nep", "en": "eng", "hi": "hin"}

# Cinematic joins between scenes. "cut" concatenates, the others overlap the
# outgoing and incoming shots with an FFmpeg xfade transition (and matching
# audio acrossfade) so the film breathes like an edit rather than a slideshow.
TRANSITIONS = {
    "cut": "",
    "dissolve": "fade",
    "fadeblack": "fadeblack",
    "wipe": "wipeleft",
}
DEFAULT_TRANSITION = "dissolve"
DEFAULT_TRANSITION_SEC = 0.6


# The synth bed is quiet by nature; at this level it sits about 12 dB under
# dialogue and stays audible in the gaps between lines.
MUSIC_VOLUME = 0.7
SFX_VOLUME = 0.55
# Side-chain ducking: the bed drops while the foreground track carries sound.
DUCK_THRESHOLD = 0.03
DUCK_RATIO = 12.0
DUCK_ATTACK_MS = 20
DUCK_RELEASE_MS = 400


class AssemblyError(RuntimeError):
    """The project cannot be rendered yet, or FFmpeg produced no usable file."""


def effective_clip(settings: Settings, project_id: str, scene_id: str) -> dict | None:
    """The clip that will be rendered: an approved lip-sync clip wins over the clip."""
    return media_service.approved_for_scene(
        settings, project_id, scene_id, "scene_lipsync"
    ) or media_service.approved_for_scene(settings, project_id, scene_id, "scene_clip")


def normalise_transition(name: str) -> str:
    """Accept only known transitions; anything else is a plain cut."""
    text = (name or "").strip().lower()
    return text if text in TRANSITIONS else "cut"


def transition_seconds(name: str, seconds: float | None, shortest: float) -> float:
    """Clamp the overlap so a short scene can never be swallowed by a dissolve."""
    if normalise_transition(name) == "cut":
        return 0.0
    wanted = DEFAULT_TRANSITION_SEC if seconds is None else float(seconds)
    limit = max(0.0, shortest * 0.4)
    return round(max(0.0, min(max(0.15, wanted), limit, 1.5)), 3)


# Dialogue takes play one after another: a short lead-in, every take, a gap
# between takes and a tail. These mirror the line layout in `routers/audio.py`,
# which fits starts inside the scene length returned here.
LINE_SPAN_LEAD_SEC = 0.15
LINE_SPAN_TAIL_SEC = 0.15
LINE_SPAN_GAP_SEC = 0.3


def scene_speech_seconds(
    settings: Settings, project_id: str, scene_id: str
) -> float:
    """How long the scene's approved voice needs when no two voices overlap.

    Dialogue is laid out line by line, so every take plus its gaps has to fit;
    a manual start that leaves a pause counts too. Whole-scene narration is one
    file and simply runs its own length. Zero means no approved voice yet.
    """
    takes: list[tuple[float, float]] = []  # (start offset, trimmed length)
    for asset in voice_lines_for_scene(settings, project_id, scene_id):
        options = asset.get("settings") or {}
        source = float(asset["duration_sec"] or 0.0)
        start = max(0.0, float(options.get("trim_start") or 0.0))
        stop = float(options.get("trim_end") or 0.0)
        if source:
            stop = min(stop, source)
        length = stop - start if stop > start else source
        if length <= 0:
            continue
        offset = max(0.0, float(options.get("offset") or 0.0))
        takes.append((offset, length))
    if takes:
        gap = project_settings.get_int(settings, project_id, "pause_line_ms") / 1000.0
        sequential = (
            LINE_SPAN_LEAD_SEC
            + sum(length for _, length in takes)
            + gap * (len(takes) - 1)
            + LINE_SPAN_TAIL_SEC
        )
        placed = max(offset + length for offset, length in takes)
        return round(max(sequential, placed), 3)

    narration = media_service.approved_for_scene(
        settings, project_id, scene_id, "narration"
    )
    if narration is not None:
        return round(float(narration["duration_sec"] or 0.0), 3)
    return 0.0


def scene_durations(
    settings: Settings, project: Project, document: StoryDocument
) -> dict[str, float]:
    """Real clip length per scene, never shorter than its voice.

    The fallback is an even split of the target, but a scene whose narration
    runs longer keeps that longer length, so voice fitting and subtitle timings
    work from the length the film will really have.
    """
    fallback = project.target_duration_sec / max(1, len(document.scenes))
    durations: dict[str, float] = {}
    for scene in document.scenes:
        clip = effective_clip(settings, project.id, scene.id)
        clip_seconds = float(clip["duration_sec"] or 0) if clip else 0.0
        speech = scene_speech_seconds(settings, project.id, scene.id)
        durations[scene.id] = round(max(clip_seconds or fallback, speech) or fallback, 3)
    return durations


def missing_clips(settings: Settings, project: Project, document: StoryDocument) -> list[str]:
    return [
        scene.id
        for scene in document.scenes
        if effective_clip(settings, project.id, scene.id) is None
    ]


def approved_music(settings: Settings, project: Project) -> dict | None:
    """The music track that will be mixed in, if any."""
    for asset in media_service.list_assets(settings, project.id, asset_type="music"):
        if asset["status"] == "approved":
            return asset
    return None


def approved_sfx(settings: Settings, project_id: str, scene_id: str) -> dict | None:
    return media_service.approved_for_scene(settings, project_id, scene_id, "sfx")


def _ensure_music_bed(settings: Settings, project: Project, total: float) -> dict:
    """The bed for this export: the approved track, or one synthesized for it.

    A cut with no music plays silent whenever nobody is speaking, which reads as
    "the video has no audio". The renderer therefore always mixes a bed, built
    from the project's own style when the user has not approved one.
    """
    directory = media_service.project_root(settings, project) / "audio" / "music"
    path = directory / f"music-auto-{uuid.uuid4().hex[:8]}.wav"
    style = (project.style or "cinematic").strip()
    info = sound_service.generate_music(path, style, max(8.0, total))
    return media_service.register(
        settings,
        project,
        asset_type="music",
        file_path=media_service.relative_path(settings, project, path),
        provider=info.get("provider") or sound_service.PROVIDER_ID,
        model="synth-pad",
        prompt=f"Automatic bed · {style}",
        status="approved",
        duration_sec=info.get("duration_sec"),
        options={
            "style": style,
            "root_hz": info.get("root_hz"),
            "mean_db": info.get("mean_db"),
            "max_db": info.get("max_db"),
            "auto": True,
        },
    )


def voice_lines_for_scene(
    settings: Settings, project_id: str, scene_id: str
) -> list[dict]:
    """One approved voice clip per dialogue line, newest first wins.

    Line clips are edited (trim/offset) in the scene panel; the timeline below
    mixes exactly what that panel shows.
    """
    latest: dict[int, dict] = {}
    for asset in media_service.list_assets(
        settings, project_id, asset_type="voice_line", scene_id=scene_id
    ):
        if asset["status"] != "approved":
            continue
        try:
            index = int((asset.get("settings") or {}).get("line_index", -1))
        except (TypeError, ValueError):
            continue
        if index < 0:
            continue
        latest.setdefault(index, asset)
    return [latest[index] for index in sorted(latest)]


def scene_line_timings(
    settings: Settings, project_id: str, scene_id: str, scene_duration: float
) -> dict[int, tuple[float, float]]:
    """Where each approved line is heard inside its scene: (offset, length)."""
    timings: dict[int, tuple[float, float]] = {}
    for asset in voice_lines_for_scene(settings, project_id, scene_id):
        options = asset.get("settings") or {}
        try:
            index = int(options.get("line_index", -1))
        except (TypeError, ValueError):
            continue
        if index < 0:
            continue
        source = float(asset["duration_sec"] or 0.0)
        trim_start = max(0.0, float(options.get("trim_start") or 0.0))
        trim_end = float(options.get("trim_end") or 0.0)
        if source:
            trim_end = min(trim_end, source)
        length = trim_end - trim_start if trim_end > trim_start else source
        length = max(0.05, min(length, scene_duration))
        start = max(
            0.0,
            min(float(options.get("offset") or 0.0), scene_duration - length),
        )
        timings[index] = (round(start, 3), round(length, 3))
    return timings


def hand_edited_srt(settings: Settings, project: Project, scene_id: str) -> str | None:
    """Approved, hand-edited subtitles for one scene, if any.

    Generated scene SRTs are ignored here: they were written against an older
    voice placement, so the render rebuilds them from the line takes. An edit
    is the user's final word and wins over the regenerated text.
    """
    asset = media_service.approved_for_scene(settings, project.id, scene_id, "subtitle")
    if asset is None or asset.get("provider") != "user":
        return None
    path = media_service.absolute_path(settings, project, asset["file_path"])
    if not path.is_file():
        return None
    text = path.read_text(encoding="utf-8")
    return text if text.strip() else None


def build_voice_track(
    settings: Settings,
    project: Project,
    lines: list[dict],
    duration: float,
    out_path: Path,
) -> None:
    """Place every dialogue line at its offset, trimmed, then pad to the clip."""
    if not lines:
        raise AssemblyError("There are no voice lines to place.")
    inputs: list[str] = []
    parts: list[str] = []
    for position, asset in enumerate(lines):
        path = media_service.absolute_path(settings, project, asset["file_path"])
        if not path.is_file():
            raise AssemblyError(f"Voice line {asset['id']} is missing its audio file.")
        options = asset.get("settings") or {}
        start = max(0.0, float(options.get("trim_start") or 0.0))
        end = float(options.get("trim_end") or 0.0)
        if end <= start:
            end = start + float(asset["duration_sec"] or 0.0) or start + 3.0
        offset = max(0.0, float(options.get("offset") or 0.0))
        # Defensive clamp: old rows may predate the fitter.
        offset = min(offset, max(0.0, duration - max(0.05, end - start)))
        delay = int(round(offset * 1000))
        inputs += ["-i", str(path)]
        parts.append(
            f"[{position}:a]aresample=48000,aformat=channel_layouts=stereo,"
            f"atrim={start:.3f}:{end:.3f},asetpts=PTS-STARTPTS,"
            f"adelay={delay}|{delay}[line{position}]"
        )
    if len(lines) == 1:
        parts.append("[line0]anull[mixed]")
    else:
        joined = "".join(f"[line{index}]" for index in range(len(lines)))
        parts.append(
            f"{joined}amix=inputs={len(lines)}:duration=longest:"
            "dropout_transition=0:normalize=0[mixed]"
        )
    # whole_dur, not bare apad: the infinite pad followed by atrim deadlocks on
    # FFmpeg 9 whenever a line ends before the scene does.
    parts.append(
        f"[mixed]apad=whole_dur={duration:.3f},atrim=0:{duration:.3f}[voice]"
    )
    ffmpeg_service.run(
        [
            "-y",
            "-loglevel",
            "error",
            *inputs,
            "-filter_complex",
            ";".join(parts),
            "-map",
            "[voice]",
            "-ar",
            "48000",
            "-ac",
            "2",
            "-c:a",
            "pcm_s16le",
            str(out_path),
        ],
        timeout=300,
    )
    if not _has_signal(out_path):
        raise AssemblyError("The dialogue voice track came out silent.")


def _has_signal(path: Path) -> bool:
    """False for a PCM file of pure digital silence (the mock voice track).

    loudnorm turns silence into NaN samples, which the AAC encoder rejects.
    """
    try:
        with wave.open(str(path), "rb") as handle:
            return any(handle.readframes(handle.getnframes()))
    except (wave.Error, EOFError, OSError):
        return True


def _build_segment(
    clip: Path,
    voice: Path | None,
    sfx: Path | None,
    out_path: Path,
    duration: float,
    width: int,
    height: int,
    hold: float = 0.0,
) -> None:
    video_chain = (
        f"[0:v]scale={width}:{height}:force_original_aspect_ratio=increase,"
        f"crop={width}:{height},fps=30,format=yuv420p"
    )
    if hold > 0:
        # The take is shorter than the voice: hold its last frame rather than
        # cutting words or letting the next scene start under them.
        video_chain += f",tpad=stop_mode=clone:stop_duration={hold:.3f}"
    parts = [video_chain + "[v]"]
    inputs = ["-i", str(clip)]

    if voice is not None:
        inputs += ["-i", str(voice)]
        normalise = "loudnorm=I=-16:TP=-1.5:LRA=11," if _has_signal(voice) else ""
        parts.append(
            "[1:a]aresample=48000,aformat=channel_layouts=stereo,"
            f"{normalise}apad=whole_dur={duration:.3f},atrim=0:{duration:.3f}[voice]"
        )
    else:
        inputs += ["-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo"]
        parts.append(
            f"[1:a]aresample=48000,aformat=channel_layouts=stereo,atrim=0:{duration:.3f}[voice]"
        )

    if sfx is not None:
        inputs += ["-i", str(sfx)]
        parts.append(
            f"[2:a]aresample=48000,aformat=channel_layouts=stereo,"
            f"volume={SFX_VOLUME},apad=whole_dur={duration:.3f},atrim=0:{duration:.3f}[fx]"
        )
        parts.append(
            "[voice][fx]amix=inputs=2:duration=first:dropout_transition=0:normalize=0[audio]"
        )
    else:
        parts.append("[voice]anull[audio]")

    ffmpeg_service.run(
        [
            "-y",
            "-loglevel",
            "error",
            *inputs,
            "-filter_complex",
            ";".join(parts),
            "-map",
            "[v]",
            "-map",
            "[audio]",
            "-t",
            f"{duration:.3f}",
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "20",
            "-c:a",
            "aac",
            "-b:a",
            "160k",
            "-ar",
            "48000",
            str(out_path),
        ],
        timeout=900,
    )


def _mix_music(joined: Path, music: Path, out_path: Path, total: float) -> None:
    """Loop the bed under the whole video with fades and side-chain ducking.

    The foreground audio (narration plus scene effects) is the side-chain key, so
    the bed drops by `DUCK_RATIO` whenever speech or an effect is audible and
    recovers with a slow release when the scene goes quiet.
    """
    fade_out = max(0.5, total - 2.5)
    chain = (
        "[0:a]aresample=48000,aformat=channel_layouts=stereo,asplit=2[key][voice];"
        "[1:a]aresample=48000,aformat=channel_layouts=stereo,"
        f"atrim=0:{total:.3f},volume={MUSIC_VOLUME},"
        "afade=t=in:st=0:d=1.5,"
        f"afade=t=out:st={fade_out:.3f}:d=2.0[music];"
        f"[music][key]sidechaincompress=threshold={DUCK_THRESHOLD}:ratio={DUCK_RATIO}:"
        f"attack={DUCK_ATTACK_MS}:release={DUCK_RELEASE_MS}:makeup=1[ducked];"
        "[voice][ducked]amix=inputs=2:duration=first:dropout_transition=0:normalize=0[aout]"
    )
    ffmpeg_service.run(
        [
            "-y",
            "-loglevel",
            "error",
            "-i",
            str(joined),
            "-stream_loop",
            "-1",
            "-i",
            str(music),
            "-filter_complex",
            chain,
            "-map",
            "0:v:0",
            "-map",
            "[aout]",
            "-t",
            f"{total:.3f}",
            "-c:v",
            "copy",
            "-c:a",
            "aac",
            "-b:a",
            "192k",
            "-ar",
            "48000",
            str(out_path),
        ],
        timeout=900,
    )


def _join_with_transitions(
    segments: list[Path],
    lengths: list[float],
    transition: str,
    overlap: float,
    out_path: Path,
) -> tuple[float, list[float]]:
    """Chain every segment with xfade/acrossfade in one encode.

    Returns the real length of the joined film and where each scene starts, so
    subtitles stay on the words they belong to.
    """
    effect = TRANSITIONS[transition]
    inputs: list[str] = []
    for segment in segments:
        inputs += ["-i", str(segment)]

    graph: list[str] = []
    video, audio = "[0:v]", "[0:a]"
    starts = [0.0]
    end = lengths[0]
    for index in range(1, len(segments)):
        offset = max(0.0, end - overlap)
        next_video, next_audio = f"[v{index}]", f"[a{index}]"
        graph.append(
            f"{video}[{index}:v]xfade=transition={effect}:"
            f"duration={overlap:.3f}:offset={offset:.3f}{next_video}"
        )
        graph.append(
            f"{audio}[{index}:a]acrossfade=d={overlap:.3f}:c1=tri:c2=tri{next_audio}"
        )
        video, audio = next_video, next_audio
        starts.append(round(offset, 3))
        end = offset + lengths[index]

    total = round(end, 3)
    fade_out = max(0.0, total - 0.6)
    graph.append(
        f"{video}fade=t=in:st=0:d=0.35,fade=t=out:st={fade_out:.3f}:d=0.6[vout]"
    )
    graph.append(f"{audio}afade=t=in:st=0:d=0.25,afade=t=out:st={fade_out:.3f}:d=0.6[aout]")

    ffmpeg_service.run(
        [
            "-y",
            "-loglevel",
            "error",
            *inputs,
            "-filter_complex",
            ";".join(graph),
            "-map",
            "[vout]",
            "-map",
            "[aout]",
            "-t",
            f"{total:.3f}",
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "20",
            "-c:a",
            "aac",
            "-b:a",
            "192k",
            "-ar",
            "48000",
            str(out_path),
        ],
        timeout=1800,
    )
    return total, starts


def _cleanup_work(work: Path) -> None:
    """Remove this render's scratch folder and the container once it is empty."""
    shutil.rmtree(work, ignore_errors=True)
    try:
        work.parent.rmdir()  # only succeeds when no other render owns it
    except OSError:
        pass


def render_scene_preview(
    settings: Settings,
    project: Project,
    scene: Scene,
    out_path: Path,
    *,
    voice: str = "dialogue",
    sfx: bool = True,
    music: bool = False,
) -> float:
    """Render one scene to an MP4 for review before the final export.

    The picture is the clip the export would use (an approved lip-sync clip
    wins) and the timings come from the same fitters, so the preview matches the
    film. `voice` picks dialogue lines, whole-scene narration or silence; the
    scene effect and the music bed are opt-in layers.
    """
    if not ffmpeg_service.binary("ffmpeg"):
        raise AssemblyError("FFmpeg is not installed, so previews are unavailable.")
    clip_asset = effective_clip(settings, project.id, scene.id)
    if clip_asset is None:
        raise AssemblyError("Approve a clip for this scene first.")
    clip_path = media_service.absolute_path(settings, project, clip_asset["file_path"])
    clip_seconds = float(
        ffmpeg_service.probe(clip_path).get("duration_sec") or 0
    ) or float(clip_asset["duration_sec"] or 0)
    if clip_seconds <= 0:
        raise AssemblyError("The clip has no readable duration.")
    # Same rule as the export: a voice that outlasts the clip holds the picture.
    speech_end = scene_speech_seconds(settings, project.id, scene.id)
    duration = round(
        max(clip_seconds, speech_end + 0.15 if speech_end else 0.0), 3
    )
    hold = round(max(0.0, duration - clip_seconds), 3)

    work = out_path.parent / f".preview-{uuid.uuid4().hex[:8]}"
    work.mkdir(parents=True, exist_ok=True)
    try:
        voice_path: Path | None = None
        if voice == "dialogue":
            lines = voice_lines_for_scene(settings, project.id, scene.id)
            if lines:
                voice_path = work / "voice.wav"
                build_voice_track(settings, project, lines, duration, voice_path)
        elif voice == "narration":
            narration = media_service.approved_for_scene(
                settings, project.id, scene.id, "narration"
            )
            if narration is None:
                raise AssemblyError("This scene has no approved narration.")
            voice_path = media_service.absolute_path(
                settings, project, narration["file_path"]
            )
        elif voice != "none":
            raise AssemblyError(f"Unknown voice option: {voice}")

        sfx_asset = approved_sfx(settings, project.id, scene.id) if sfx else None
        sfx_path = (
            media_service.absolute_path(settings, project, sfx_asset["file_path"])
            if sfx_asset
            else None
        )
        width, height = ffmpeg_service.frame_size(project.aspect_ratio)
        segment = work / "segment.mp4"
        _build_segment(
            clip_path, voice_path, sfx_path, segment, duration, width, height, hold
        )
        body = segment
        if music:
            bed = approved_music(settings, project)
            if bed is None:
                raise AssemblyError("There is no approved music bed to mix.")
            mixed = work / "mixed.mp4"
            _mix_music(
                segment,
                media_service.absolute_path(settings, project, bed["file_path"]),
                mixed,
                duration,
            )
            body = mixed
        out_path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(body, out_path)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return duration


def render(
    settings: Settings,
    project: Project,
    document: StoryDocument,
    progress: Callable[[str], None] | None = None,
    transition: str = "cut",
    transition_sec: float | None = None,
) -> dict:
    if not document.scenes:
        raise AssemblyError("This project has no scenes to render.")
    if not ffmpeg_service.binary("ffmpeg"):
        raise AssemblyError("FFmpeg is not installed, so rendering is unavailable.")

    missing = missing_clips(settings, project, document)
    if missing:
        raise AssemblyError(
            "Approve a clip for every scene first. Missing: " + ", ".join(missing)
        )

    width, height = ffmpeg_service.frame_size(project.aspect_ratio)
    root = media_service.project_root(settings, project)
    work = root / "exports" / "work" / uuid.uuid4().hex[:8]
    work.mkdir(parents=True, exist_ok=True)

    music_asset = approved_music(settings, project)

    segments: list[Path] = []
    lengths: list[float] = []
    durations: dict[str, float] = {}
    effect = normalise_transition(transition)
    sfx_scenes = 0
    total_scenes = len(document.scenes)

    try:
        for index, scene in enumerate(document.scenes, start=1):
            job_service.check_cancel()
            if progress:
                progress(
                    f"Scene {index}/{total_scenes}: {scene.title or scene.id}",
                    done=index,
                    total=total_scenes,
                )
            clip_asset = effective_clip(settings, project.id, scene.id)
            assert clip_asset is not None  # checked above
            clip_path = media_service.absolute_path(settings, project, clip_asset["file_path"])
            # Measure the file, not the requested length: an engine may hand
            # back a shorter take than it was asked for.
            clip_seconds = float(
                ffmpeg_service.probe(clip_path).get("duration_sec") or 0
            ) or float(clip_asset["duration_sec"] or 0)
            if clip_seconds <= 0:
                raise AssemblyError(f"Clip for {scene.id} has no readable duration.")
            # A voice that outlasts the clip is never cut and never spills into
            # the next scene: the picture holds its last frame until the speech
            # (plus the transition overlap, which must stay silent) is done.
            speech_end = scene_speech_seconds(settings, project.id, scene.id)
            guard = 0.15 + (
                min(
                    1.5,
                    max(
                        0.15,
                        DEFAULT_TRANSITION_SEC
                        if transition_sec is None
                        else float(transition_sec),
                    ),
                )
                if effect != "cut"
                else 0.0
            )
            duration = round(
                max(clip_seconds, speech_end + guard if speech_end else 0.0), 3
            )
            hold = round(max(0.0, duration - clip_seconds), 3)
            # Keep the measured length: subtitles use these, not clip metadata.
            durations[scene.id] = duration

            line_assets = voice_lines_for_scene(settings, project.id, scene.id)
            if line_assets:
                voice_path = work / f"voice-{index:03d}.wav"
                build_voice_track(
                    settings, project, line_assets, duration, voice_path
                )
            else:
                narration = media_service.approved_for_scene(
                    settings, project.id, scene.id, "narration"
                )
                voice_path = (
                    media_service.absolute_path(
                        settings, project, narration["file_path"]
                    )
                    if narration
                    else None
                )
            sfx_asset = approved_sfx(settings, project.id, scene.id)
            sfx_path = (
                media_service.absolute_path(settings, project, sfx_asset["file_path"])
                if sfx_asset
                else None
            )
            if sfx_path is not None:
                sfx_scenes += 1

            segment = work / f"seg-{index:03d}.mp4"
            _build_segment(
                clip_path, voice_path, sfx_path, segment, duration, width, height, hold
            )
            segments.append(segment)
            lengths.append(round(duration, 3))

        job_service.check_cancel()
        overlap = transition_seconds(effect, transition_sec, min(lengths))
        starts: list[float] = []
        joined = work / "joined.mp4"
        if effect != "cut" and overlap > 0 and len(segments) > 1:
            if progress:
                progress(f"Joining scenes with {effect} transitions…")
            _, starts = _join_with_transitions(
                segments, lengths, effect, overlap, joined
            )
        else:
            effect, overlap = "cut", 0.0
            if progress:
                progress("Joining scenes…")
            concat_file = work / "concat.txt"
            concat_file.write_text(
                "".join(f"file '{segment.as_posix()}'\n" for segment in segments),
                encoding="utf-8",
            )
            ffmpeg_service.run(
                [
                    "-y",
                    "-loglevel",
                    "error",
                    "-f",
                    "concat",
                    "-safe",
                    "0",
                    "-i",
                    str(concat_file),
                    "-c",
                    "copy",
                    str(joined),
                ],
                timeout=900,
            )
            cursor = 0.0
            for length in lengths:
                starts.append(round(cursor, 3))
                cursor += length
            if not starts:
                starts = [0.0]

        total = float(ffmpeg_service.probe(joined).get("duration_sec") or 0)
        if total <= 0:
            raise AssemblyError("The joined video has no usable duration.")
        scene_starts = {
            scene.id: starts[index]
            for index, scene in enumerate(document.scenes)
            if index < len(starts)
        }

        music_asset = music_asset or _ensure_music_bed(settings, project, total)
        music_path = (
            media_service.absolute_path(settings, project, music_asset["file_path"])
            if music_asset
            else None
        )

        body = joined
        if music_path is not None:
            if progress:
                progress("Mixing the music bed…")
            mixed = work / "mixed.mp4"
            _mix_music(joined, music_path, mixed, total)
            levels = ffmpeg_service.audio_levels(mixed)
            if levels["max_db"] is None or levels["max_db"] <= -60:
                raise AssemblyError("The music bed did not make it into the mix.")
            body = mixed

        if progress:
            progress("Adding subtitles…")
        line_timings = {
            scene.id: scene_line_timings(
                settings, project.id, scene.id, durations[scene.id]
            )
            for scene in document.scenes
        }
        accepted_by_scene = {
            scene.id: dialogue_drafts.accepted_texts(settings, project.id, scene)
            for scene in document.scenes
        }
        edited_scene_srt = {
            scene.id: text
            for scene in document.scenes
            if (text := hand_edited_srt(settings, project, scene.id))
        }
        srt_text = subtitle_service.document_srt(
            document,
            durations,
            line_timings,
            start_overrides=scene_starts,
            accepted_by_scene=accepted_by_scene,
            edited_scene_srt=edited_scene_srt,
        )
        # A film with no dialogue or narration has no cues. FFmpeg refuses an
        # empty SRT input (“Invalid data found”), so the track is omitted
        # instead of failing the whole export.
        has_subtitles = bool(srt_text.strip())
        srt_path = work / "subtitles.srt"
        srt_path.write_text(srt_text, encoding="utf-8")

        exports_dir = root / "exports"
        exports_dir.mkdir(parents=True, exist_ok=True)
        stamp = utcnow().replace(":", "").replace("-", "")[:15]
        name = f"{storage.slugify(project.title, 'project')}-{stamp}"
        final_path = exports_dir / f"{name}.mp4"
        final_srt = exports_dir / f"{name}.srt"

        inputs = ["-i", str(body)]
        maps = ["-map", "0:v:0", "-map", "0:a:0"]
        subtitle_options: list[str] = []
        if has_subtitles:
            shutil.copyfile(srt_path, final_srt)
            inputs += ["-i", str(final_srt)]
            maps += ["-map", "1:0"]
            subtitle_options = [
                "-c:s",
                "mov_text",
                "-metadata:s:s:0",
                f"language={LANGUAGE_TAGS.get(document.language, 'und')}",
            ]

        ffmpeg_service.run(
            [
                "-y",
                "-loglevel",
                "error",
                *inputs,
                *maps,
                "-c",
                "copy",
                *subtitle_options,
                "-movflags",
                "+faststart",
                str(final_path),
            ],
            timeout=900,
        )

        info = ffmpeg_service.probe(final_path)
        if not info.get("has_audio"):
            raise AssemblyError("The export has no audio track.")
        if not info.get("video_codec"):
            raise AssemblyError("The export has no video track.")
        if (info.get("duration_sec") or 0) < 0.5:
            raise AssemblyError("The exported video has no usable duration.")
        if (info.get("width"), info.get("height")) != (width, height):
            raise AssemblyError(
                f"The export is {info.get('width')}x{info.get('height')}, expected {width}x{height}."
            )
        levels = ffmpeg_service.audio_levels(final_path)
        if levels["max_db"] is None or levels["max_db"] <= -60:
            raise AssemblyError(
                "The export's audio came out silent. Voice the scenes with "
                "VoiceStudio (or import recordings), then render again."
            )
    except AssemblyError:
        raise
    except Exception as exc:  # FFmpegError, OSError, ...
        # The work folder is kept for inspection when something goes wrong.
        raise AssemblyError(f"Assembly failed: {exc}") from exc

    if has_subtitles:
        media_service.register(
            settings,
            project,
            asset_type="subtitle",
            file_path=media_service.relative_path(settings, project, final_srt),
            provider="generated",
            model="srt",
            prompt="Combined subtitles (final export)",
            status="approved",
            options={"version": "final"},
        )
    export = media_service.register(
        settings,
        project,
        asset_type="export",
        file_path=media_service.relative_path(settings, project, final_path),
        provider="ffmpeg",
        model="libx264/aac/mov_text",
        prompt=f"{total_scenes} scenes, narration, subtitles, music, sfx",
        status="approved",
        width=info["width"],
        height=info["height"],
        duration_sec=info["duration_sec"],
        options={
            "aspect_ratio": project.aspect_ratio,
            "scenes": total_scenes,
            "file_size": final_path.stat().st_size,
            "transition": effect,
            "transition_sec": overlap,
            "music": music_asset["file_path"] if music_asset else None,
            "music_auto": bool((music_asset.get("settings") or {}).get("auto"))
            if music_asset
            else False,
            "sfx_scenes": sfx_scenes,
            "mean_db": levels["mean_db"],
            "max_db": levels["max_db"],
        },
    )
    media_service.forward_stage(settings, project, "COMPLETED")

    _cleanup_work(work)

    return {
        "asset_id": export["id"],
        "url": export["url"],
        "file_path": export["file_path"],
        "duration_sec": export["duration_sec"],
        "width": export["width"],
        "height": export["height"],
        "size_bytes": final_path.stat().st_size,
        "scenes": total_scenes,
        "music": bool(music_asset),
        "music_auto": bool((music_asset.get("settings") or {}).get("auto"))
        if music_asset
        else False,
        "sfx_scenes": sfx_scenes,
        "max_db": levels["max_db"],
    }
