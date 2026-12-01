"""Narration, subtitles, background music and per-scene sound effects."""

from __future__ import annotations

import hashlib
import json
import uuid
import wave
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, Field

from ..config import Settings
from ..database import get_db
from ..deps import get_settings
from ..models.project import Project
from ..models.story import DialogueLine, Scene, StoryCharacter, StoryDocument
from ..services import (
    lock_service,
    assembly_service,
    audio_assembly,
    audio_join,
    chunk_overrides,
    dialogue_chunker,
    dialogue_drafts,
    ffmpeg_service,
    nepali_text,
    project_settings,
    job_service,
    media_service,
    narration_service,
    project_store,
    sound_service,
    story_service,
    subtitle_service,
    tts_service,
    voice_profile_service,
)

router = APIRouter(prefix="/projects/{project_id}", tags=["audio"])

AUDIO_SUFFIXES = {".wav", ".mp3", ".m4a", ".aac", ".aiff", ".flac", ".ogg"}


class VoiceRequest(BaseModel):
    # Empty means "pick the best engine": VoiceStudio when it is installed.
    provider: str = Field(default="", max_length=40)
    voice: str = Field(default="", max_length=120)


class CharacterVoiceRequest(BaseModel):
    mode: str = Field(default="design", max_length=20)  # design | select
    description: str = Field(default="", max_length=600)
    voice_id: str = Field(default="", max_length=120)
    voice_name: str = Field(default="", max_length=160)
    emotion: str | None = Field(default=None, max_length=40)
    speed: float | None = Field(default=None, ge=0.5, le=2.0)
    instruct: str | None = Field(default=None, max_length=200)


class LineRequest(BaseModel):
    indexes: list[int] = Field(default_factory=list, max_length=40)
    emotion: str = Field(default="", max_length=40)
    speed: float | None = Field(default=None, ge=0.5, le=2.0)
    # Positions to re-synthesize when re-taking one line (0-based chunk list).
    chunk_indexes: list[int] = Field(default_factory=list, max_length=20)


class LineUpdate(BaseModel):
    emotion: str | None = Field(default=None, max_length=40)
    speed: float | None = Field(default=None, ge=0.5, le=2.0)
    offset: float | None = Field(default=None, ge=0.0, le=120.0)
    trim_start: float | None = Field(default=None, ge=0.0, le=120.0)
    trim_end: float | None = Field(default=None, ge=0.0, le=120.0)


class SubtitleRequest(BaseModel):
    duration: float | None = Field(default=None, gt=0, le=600)


class SubtitleEdit(BaseModel):
    text: str = Field(min_length=1, max_length=200_000)


class MusicRequest(BaseModel):
    provider: str = Field(default="mock", max_length=40)
    style: str = Field(default="", max_length=120)
    duration: float | None = Field(default=None, gt=1, le=600)


class SfxRequest(BaseModel):
    provider: str = Field(default="mock", max_length=40)
    kind: str = Field(default="ambience", max_length=40)


def _project(settings: Settings, project_id: str) -> Project:
    try:
        return project_store.fetch_project(settings, project_id)
    except project_store.ProjectNotFound:
        raise HTTPException(status_code=404, detail="Project not found") from None


def _document(settings: Settings, project: Project) -> StoryDocument:
    document = story_service.current_document(settings, project)
    if document is None:
        raise HTTPException(status_code=409, detail="Generate a story first.")
    return document


def _scene(document: StoryDocument, scene_id: str) -> Scene:
    scene = next((item for item in document.scenes if item.id == scene_id), None)
    if scene is None:
        raise HTTPException(status_code=404, detail=f"Scene {scene_id} is not in the story.")
    return scene


# --------------------------------------------------------------------------- #
# Character voice profiles (VoiceStudio)
# --------------------------------------------------------------------------- #

def _character(document: StoryDocument, character_id: str) -> StoryCharacter:
    character = next((item for item in document.characters if item.id == character_id), None)
    if character is None:
        raise HTTPException(
            status_code=404, detail=f"Character {character_id} is not in the story."
        )
    return character


@router.get("/voices")
def list_voices(project_id: str, settings: Settings = Depends(get_settings)) -> dict:
    project = _project(settings, project_id)
    document = _document(settings, project)
    profiles = {
        row["character_id"]: voice_profile_service.profile_public(row)
        for row in (
            voice_profile_service.profile(settings, project.id, character.id)
            for character in [*document.characters]
        )
        if row is not None
    }
    narrator = voice_profile_service.profile(settings, project.id, "narrator")
    status = tts_service.voicestudio_status(settings)
    return {
        "characters": [
            {
                "id": character.id,
                "name": character.name,
                "role": character.role,
                "voice_notes": character.voice_notes,
                "profile": profiles.get(character.id),
            }
            for character in document.characters
        ],
        "narrator": voice_profile_service.profile_public(narrator) if narrator else None,
        "emotions": tts_service.EMOTIONS,
        "provider": status,
        "available_voices": (
            tts_service.list_voices(settings) if status["running"] else []
        ),
    }


@router.get("/voices/saved")
def saved_voices(project_id: str, settings: Settings = Depends(get_settings)) -> dict:
    """Every voice saved in VoiceStudio, including cloned ones.

    `/voices` only includes them when VoiceStudio already runs, so opening a
    project stays fast. This is the on-demand list: it starts the app if needed
    (the first call can take ~45 s while the model warms up).
    """
    _project(settings, project_id)
    status = tts_service.voicestudio_status(settings)
    if not status["available"]:
        raise HTTPException(status_code=409, detail="VoiceStudio is not installed.")
    voices = tts_service.list_voices(settings)
    return {"voices": voices, "running": status["running"]}


@router.post("/voices/preload")
def preload_voices(
    project_id: str, settings: Settings = Depends(get_settings)
) -> dict:
    """Warm VoiceStudio when a project opens, without blocking the studio."""
    _project(settings, project_id)
    return tts_service.preload(settings)


@router.post("/characters/{character_id}/voice")
def set_character_voice(
    project_id: str,
    character_id: str,
    payload: CharacterVoiceRequest,
    settings: Settings = Depends(get_settings),
) -> dict:
    project = _project(settings, project_id)
    document = _document(settings, project)
    character = _character(document, character_id)
    _guard(settings, project.id, "character", character_id)

    if payload.mode == "select":
        if not payload.voice_id.strip():
            raise HTTPException(status_code=422, detail="Pick a VoiceStudio voice.")
        previous = voice_profile_service.profile(settings, project.id, character_id)
        profile = voice_profile_service.upsert_profile(
            settings,
            project.id,
            character_id,
            voice_id=payload.voice_id.strip(),
            voice_name=payload.voice_name.strip() or payload.voice_id.strip(),
            language=(previous or {}).get("language") or document.language,
            description=(previous or {}).get("description")
            or voice_profile_service.voice_description(character),
            instruct=payload.instruct,
            emotion=payload.emotion,
            speed=payload.speed,
        )
        return {"profile": voice_profile_service.profile_public(profile)}

    description = payload.description.strip() or voice_profile_service.voice_description(character)
    try:
        created = tts_service.design_voice(
            settings,
            name=f"{character.name or character.id} · {project.id[:6]}",
            description=voice_profile_service.design_text(description, character),
            language=document.language,
        )
    except tts_service.TTSUnavailable as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    profile = voice_profile_service.upsert_profile(
        settings,
        project.id,
        character_id,
        voice_id=created["id"],
        voice_name=created["name"],
        language=document.language,
        description=description,
        instruct=payload.instruct,
        emotion=payload.emotion,
        speed=payload.speed,
    )
    return {"profile": voice_profile_service.profile_public(profile)}


@router.post("/characters/{character_id}/voice/clone")
async def clone_character_voice(
    project_id: str,
    character_id: str,
    request: Request,
    filename: str = Query(..., min_length=1, max_length=160),
    settings: Settings = Depends(get_settings),
) -> dict:
    """Clone a character voice from a short reference recording."""
    project = _project(settings, project_id)
    document = _document(settings, project)
    character = _character(document, character_id)
    _guard(settings, project.id, "character", character_id)

    suffix = Path(filename).suffix.lower()
    if suffix not in AUDIO_SUFFIXES:
        raise HTTPException(status_code=415, detail="Use a WAV, MP3, M4A or AIFF clip.")
    body = await request.body()
    if not body:
        raise HTTPException(status_code=400, detail="Empty upload.")
    if len(body) > settings.max_upload_mb * 1024 * 1024:
        raise HTTPException(
            status_code=413, detail=f"File is larger than {settings.max_upload_mb} MB."
        )

    directory = media_service.project_root(settings, project) / "voices"
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{character_id}-ref-{uuid.uuid4().hex[:8]}{suffix}"
    path.write_bytes(body)
    try:
        info = ffmpeg_service.probe(path)
    except ffmpeg_service.FFmpegError:
        path.unlink(missing_ok=True)
        raise HTTPException(status_code=415, detail="That file is not readable audio.") from None
    if not info.get("has_audio"):
        path.unlink(missing_ok=True)
        raise HTTPException(status_code=415, detail="That file has no audio track.")

    try:
        created = tts_service.clone_voice(
            settings,
            name=f"{character.name or character.id} · {project.id[:6]}",
            audio_path=path,
            language=document.language,
        )
    except tts_service.TTSUnavailable as exc:
        path.unlink(missing_ok=True)
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    profile = voice_profile_service.upsert_profile(
        settings,
        project.id,
        character_id,
        voice_id=created["id"],
        voice_name=created["name"],
        language=document.language,
        description="Cloned from a reference recording.",
        reference_path=media_service.relative_path(settings, project, path),
    )
    return {"profile": voice_profile_service.profile_public(profile), "duration_sec": info.get("duration_sec")}


@router.delete("/characters/{character_id}/voice")
def delete_character_voice(
    project_id: str,
    character_id: str,
    settings: Settings = Depends(get_settings),
) -> dict:
    project = _project(settings, project_id)
    with get_db(settings) as conn:
        conn.execute(
            "DELETE FROM voice_profiles WHERE project_id = ? AND character_id = ?",
            (project.id, character_id),
        )
    return {"deleted": True, "character_id": character_id}


# --------------------------------------------------------------------------- #
# Dialogue lines: one clip per line, placed on the scene timeline
# --------------------------------------------------------------------------- #

LINE_LEAD_SEC = 0.15
LINE_TAIL_SEC = 0.15
LINE_MAX_GAP_SEC = 0.3


def _line_length(asset: dict) -> float:
    options = asset.get("settings") or {}
    source = float(asset["duration_sec"] or 0.0)
    start = max(0.0, float(options.get("trim_start") or 0.0))
    end = min(float(options.get("trim_end") or 0.0), source) if source else float(
        options.get("trim_end") or 0.0
    )
    length = end - start if end > start else source
    return max(0.05, length)


def _layout_offsets(
    lengths: dict[int, float],
    scene_duration: float,
    manual_offsets: dict[int, float],
    gap_seconds: float | None = None,
) -> dict[int, float]:
    """Distribute lines across a scene without running past its end.

    The gap is derived from the free time, so all takes fit exactly when they
    can. When the takes themselves exceed the clip, the gap is negative and
    lines overlap; nothing is truncated. Manual starts are kept when possible.
    """
    if not lengths:
        return {}
    lead = min(LINE_LEAD_SEC, scene_duration * 0.05)
    tail = min(LINE_TAIL_SEC, scene_duration * 0.05)
    available = max(0.1, scene_duration - lead - tail)
    # The project's pause may be longer than the old fixed gap (a dramatic
    # beat), so it raises the cap; the free space still decides the real gap and
    # lines never overlap just because a pause was requested.
    max_gap = LINE_MAX_GAP_SEC
    if gap_seconds is not None:
        max_gap = max(max_gap, max(0.0, float(gap_seconds)))
    gap = max_gap
    if len(lengths) > 1:
        gap = min(max_gap, (available - sum(lengths.values())) / (len(lengths) - 1))

    cursor = lead
    offsets: dict[int, float] = {}
    for index in sorted(lengths):
        length = lengths[index]
        manual = manual_offsets.get(index)
        offset = float(manual) if manual is not None else cursor
        offset = max(0.0, min(offset, max(0.0, scene_duration - length)))
        offsets[index] = round(offset, 3)
        cursor = offset + length + gap
    return offsets


def _fit_scene_offsets(
    settings: Settings, project: Project, document: StoryDocument, scene: Scene
) -> dict[int, float]:
    """Persist the fitted starts for every approved line in the scene."""
    latest = _line_assets(settings, project.id, scene.id)
    approved = [
        (index, asset)
        for index, asset in sorted(latest.items())
        if asset["status"] == "approved"
    ]
    if not approved:
        return {}
    durations = assembly_service.scene_durations(settings, project, document)
    scene_duration = max(0.5, float(durations.get(scene.id) or 5.0))
    lengths = {index: _line_length(asset) for index, asset in approved}
    manual_offsets = {}
    for index, asset in approved:
        options = asset.get("settings") or {}
        if options.get("offset_manual"):
            manual_offsets[index] = float(options.get("offset") or 0.0)

    offsets = _layout_offsets(
        lengths,
        scene_duration,
        manual_offsets,
        project_settings.get_int(settings, project.id, "pause_line_ms") / 1000.0,
    )
    changed = False
    for index, asset in approved:
        options = dict(asset.get("settings") or {})
        rounded = offsets[index]
        if abs(float(options.get("offset") or 0.0) - rounded) > 0.0005:
            options["offset"] = rounded
            media_service.update_options(settings, project.id, asset["id"], options)
            changed = True
    if changed:
        # Auto-generated SRT no longer matches the new placement; hand-edited
        # subtitles are left alone.
        for asset in media_service.list_assets(
            settings, project.id, asset_type="subtitle", scene_id=scene.id
        ):
            if asset["status"] == "approved" and asset["provider"] == "generated":
                media_service.set_status(settings, project.id, asset["id"], "stale")
    return offsets


def _line_assets(settings: Settings, project_id: str, scene_id: str) -> dict[int, dict]:
    latest: dict[int, dict] = {}
    for asset in media_service.list_assets(
        settings, project_id, asset_type="voice_line", scene_id=scene_id
    ):
        try:
            index = int((asset.get("settings") or {}).get("line_index", -1))
        except (TypeError, ValueError):
            continue
        if index >= 0:
            latest.setdefault(index, asset)
    return latest


@router.post("/scenes/{scene_id}/lines", status_code=status.HTTP_202_ACCEPTED)
def generate_lines(
    project_id: str,
    scene_id: str,
    payload: LineRequest,
    settings: Settings = Depends(get_settings),
) -> dict:
    project = _project(settings, project_id)
    document = _document(settings, project)
    scene = _scene(document, scene_id)
    _guard(settings, project.id, "narration", scene_id)
    if not tts_service.voicestudio_status(settings)["available"]:
        raise HTTPException(status_code=409, detail="VoiceStudio is not installed.")

    indexes = list(dict.fromkeys(payload.indexes)) or list(range(len(scene.dialogue)))
    if any(index < 0 or index >= len(scene.dialogue) for index in indexes):
        raise HTTPException(status_code=422, detail="A line index is out of range.")
    if not any(narration_service.spoken(scene.dialogue[index].text) for index in indexes):
        raise HTTPException(status_code=409, detail="Those lines have no text to speak.")

    job_id = job_service.create_job(
        settings,
        project.id,
        "scene_voice",
        f"{len(indexes)} dialogue line(s) for {scene_id}",
    )
    job_service.run_async(
        settings, job_id, lambda: _run_lines(settings, project, scene_id, payload)
    )
    return {"job_id": job_id, "status": "queued"}


def _run_lines(
    settings: Settings, project: Project, scene_id: str, payload: LineRequest
) -> dict:
    document = story_service.current_document(settings, project)
    if document is None:
        raise media_service.MediaError("Generate a story first.")
    scene = _scene(document, scene_id)
    indexes = payload.indexes or list(range(len(scene.dialogue)))
    # The approved spoken version is voiced instead of the screenplay line, but
    # only while the line still matches the text it was accepted for.
    accepted = dialogue_drafts.accepted_texts(settings, project.id, scene)
    generated: list[dict] = []
    errors: list[dict] = []

    for index in indexes:
        job_service.check_cancel()
        line = scene.dialogue[index]
        accepted_text = accepted.get(index) or ""
        # Normalize and apply the project's approved pronunciation mappings; the
        # screenplay and the accepted text itself are never modified.
        text = nepali_text.prepare_for_speech(
            settings, project, narration_service.spoken(accepted_text or line.text)
        )
        if not text:
            continue
        character = next(
            (item for item in document.characters if item.id == line.character_id), None
        )
        if character is not None:
            profile = voice_profile_service.ensure_profile(settings, project, document, character)
            speaker = character.name or character.id
        else:
            profile = voice_profile_service.ensure_narrator_profile(settings, project, document)
            speaker = "Narrator"

        previous = (_line_assets(settings, project.id, scene_id).get(index) or {}).get(
            "settings"
        ) or {}
        keep_offset = bool(previous.get("offset_manual"))
        # The story's direction wins over the character's saved default; a pick
        # made in the line panel (emotion_manual) wins over the story.
        story_emotion = line.emotion or scene.emotion
        mapped = tts_service.emotion_for(story_emotion) if story_emotion else ""
        emotion = (
            payload.emotion
            or (previous.get("emotion") if previous.get("emotion_manual") else "")
            or mapped
            or previous.get("emotion")
            or profile["emotion"]
            or "neutral"
        )
        preset = tts_service.emotion_preset(emotion)
        spoken_language = tts_service.detect_language(text, document.language)
        profile_speed = float(profile["speed"] or 1.0)
        explicit = payload.speed or previous.get("speed")
        speed = (
            float(explicit)
            if explicit
            else profile_speed
            if profile_speed != 1.0
            else tts_service.clamp_pace(
                float(preset["speed"]) * tts_service.pace_for(story_emotion)
            )
        )
        try:
            asset = _synthesize_line(
                settings,
                project,
                scene,
                index,
                line=line,
                text=text,
                profile=profile,
                speaker=speaker,
                emotion=emotion,
                speed=speed,
                language=spoken_language,
                previous=previous,
                keep_offset=keep_offset,
                accepted=bool(accepted_text),
                accepted_text=accepted_text,
                # An inline cue (laughter, sigh) belongs to a line written with
                # that emotion; a scene-wide mood only shapes pace and pitch.
                with_tag=bool(
                    payload.emotion or line.emotion or previous.get("emotion_manual")
                ),
                force_chunks=(
                    set(payload.chunk_indexes) if len(indexes) == 1 else set()
                ),
            )
        except job_service.JobCancelled:
            raise
        except Exception as exc:  # noqa: BLE001 - one line must not lose the others
            errors.append({"index": index, "error": str(exc)[:300]})
            continue
        generated.append(asset)

    # Fit the whole scene: shrink gaps, or overlap if the takes are longer.
    offsets = _fit_scene_offsets(settings, project, document, scene)

    narration_service.maybe_audio_ready(settings, project, document)
    return {
        "scene_id": scene_id,
        "errors": errors,
        "lines": [
            {
                "asset_id": asset["id"],
                "index": int(asset["settings"].get("line_index", -1)),
                "url": asset["url"],
                "duration_sec": asset["duration_sec"],
                "offset": offsets.get(
                    int(asset["settings"].get("line_index", -1)),
                    asset["settings"].get("offset", 0.0),
                ),
            }
            for asset in generated
        ],
    }


class BatchLineRequest(BaseModel):
    scene_ids: list[str] = Field(default_factory=list, max_length=60)
    only_missing: bool = True


def _line_is_current(
    asset: dict | None, line: DialogueLine, accepted_text: str
) -> bool:
    """A ready/approved take made from the line and spoken text on screen now."""
    if asset is None or asset["status"] in {"stale", "rejected", "failed"}:
        return False
    options = asset.get("settings") or {}
    if (options.get("source_text") or "").strip() != (getattr(line, "text", "") or "").strip():
        return False
    stored_accepted = options.get("accepted_text")
    if isinstance(stored_accepted, str):
        return stored_accepted.strip() == (accepted_text or "").strip()
    # Older takes only recorded whether an accepted version was used; without
    # the text they cannot prove they match today's line.
    return not options.get("naturalized")


def _line_voice_targets(
    settings: Settings,
    project: Project,
    scenes: list[Scene],
    only_missing: bool,
) -> tuple[dict[str, list[int]], list[dict]]:
    targets: dict[str, list[int]] = {}
    skipped: list[dict] = []
    for scene in scenes:
        if lock_service.is_locked(settings, project.id, "narration", scene.id):
            skipped.append({"scene_id": scene.id, "reason": "the narration is locked"})
            continue
        accepted = dialogue_drafts.accepted_texts(settings, project.id, scene)
        by_index: dict[int, list[dict]] = {}
        for asset in media_service.list_assets(
            settings, project.id, asset_type="voice_line", scene_id=scene.id
        ):
            try:
                index = int((asset.get("settings") or {}).get("line_index", -1))
            except (TypeError, ValueError):
                continue
            if index >= 0:
                by_index.setdefault(index, []).append(asset)
        indexes: list[int] = []
        for index, line in enumerate(scene.dialogue):
            if not narration_service.spoken(line.text):
                continue
            if only_missing and any(
                _line_is_current(asset, line, accepted.get(index) or "")
                for asset in by_index.get(index, [])
            ):
                continue
            indexes.append(index)
        if indexes:
            targets[scene.id] = indexes
    return targets, skipped


@router.post("/dialogue-lines/voice", status_code=status.HTTP_202_ACCEPTED)
def generate_missing_lines(
    project_id: str,
    payload: BatchLineRequest,
    settings: Settings = Depends(get_settings),
) -> dict:
    """Voice every dialogue line that has no current take, across scenes."""
    project = _project(settings, project_id)
    document = _document(settings, project)
    if not tts_service.voicestudio_status(settings)["available"]:
        raise HTTPException(status_code=409, detail="VoiceStudio is not installed.")

    known = {scene.id for scene in document.scenes}
    if payload.scene_ids:
        unknown = [scene_id for scene_id in payload.scene_ids if scene_id not in known]
        if unknown:
            raise HTTPException(
                status_code=404, detail="Not in this story: " + ", ".join(unknown)
            )
        wanted = [scene for scene in document.scenes if scene.id in set(payload.scene_ids)]
    else:
        wanted = list(document.scenes)
    targets, skipped = _line_voice_targets(
        settings, project, wanted, payload.only_missing
    )
    line_count = sum(len(indexes) for indexes in targets.values())
    if not targets:
        raise HTTPException(
            status_code=409, detail="Every dialogue line already has a current take."
        )

    job_id = job_service.create_job(
        settings,
        project.id,
        "scene_voice",
        f"{line_count} dialogue lines across {len(targets)} scenes",
    )
    job_service.run_async(
        settings,
        job_id,
        lambda: _run_line_batch(settings, project, targets),
    )
    return {
        "job_id": job_id,
        "status": "queued",
        "scene_ids": list(targets),
        "line_count": line_count,
        "skipped": skipped,
    }


def _run_line_batch(
    settings: Settings, project: Project, targets: dict[str, list[int]]
) -> dict:
    """Voice the queued lines scene by scene, keeping each scene's earlier takes."""
    created: list[dict] = []
    failed: list[dict] = []
    for scene_id, indexes in targets.items():
        job_service.check_cancel()
        try:
            result = _run_lines(
                settings,
                project,
                scene_id,
                LineRequest(indexes=indexes),
            )
        except job_service.JobCancelled:
            raise
        except Exception as exc:  # noqa: BLE001 - keep the other scenes
            failed.append({"scene_id": scene_id, "error": str(exc)[:300]})
            continue
        created.extend(result.get("lines") or [])
        failed.extend(
            {
                "scene_id": scene_id,
                "index": item.get("index"),
                "error": item.get("error") or "line failed",
            }
            for item in (result.get("errors") or [])
        )
    if not created:
        detail = "; ".join(
            f"{item.get('scene_id')}: {item.get('error')}" for item in failed
        )[:800]
        raise tts_service.TTSUnavailable("No dialogue line could be voiced: " + detail)
    return {"count": len(created), "lines": created, "failed": failed}


def _cache_key(payload: dict) -> str:
    """Stable short key for text + voice + provider + settings."""
    blob = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:12]


def _wav_duration(path: Path) -> float:
    try:
        with wave.open(str(path), "rb") as source:
            rate = source.getframerate() or 1
            return round(source.getnframes() / float(rate), 3)
    except (OSError, wave.Error):
        return 0.0


def _synthesize_line(
    settings: Settings,
    project: Project,
    scene: Scene,
    index: int,
    *,
    line: DialogueLine,
    text: str,
    profile: dict,
    speaker: str,
    emotion: str,
    speed: float,
    language: str,
    previous: dict,
    keep_offset: bool,
    accepted: bool,
    accepted_text: str,
    with_tag: bool,
    force_chunks: set[int],
) -> dict:
    """Synthesize one dialogue line chunk by chunk and join the clips.

    Each chunk file is cached by its own text, voice, provider and synthesis
    settings, so re-taking a line only speaks the chunks that changed. The
    joined take is a normal `voice_line` asset carrying its chunk manifest.
    """
    directory = media_service.scene_dir(settings, project, scene.id)
    settings_key = {
        "voice": profile["voice_id"],
        "provider": "voicestudio",
        "emotion": emotion,
        "speed": speed,
        "language": language,
        "tag": with_tag,
        "instruct": profile.get("instruct") or "",
    }
    max_chars = project_settings.get_int(settings, project.id, "chunk_chars")
    pause_ms = project_settings.get_int(settings, project.id, "pause_chunk_ms")
    pieces = chunk_overrides.apply(
        dialogue_chunker.chunk(text, max_chars=max_chars),
        chunk_overrides.for_line(settings, project.id, scene.id, index),
    )
    if not pieces:
        raise media_service.MediaError("This line has no text to speak.")

    manifest: list[dict] = []
    chunk_paths: list[Path] = []
    for position, piece in enumerate(pieces):
        key = _cache_key({**settings_key, "text": piece["text"]})
        chunk_path = directory / f"line-{index:02d}-{piece['id']}-{key}.wav"
        forced = position in (force_chunks or set())
        if forced or not (chunk_path.exists() and chunk_path.stat().st_size > 0):
            info = tts_service.speak(
                settings,
                text=piece["text"],
                out_path=chunk_path,
                voice=profile["voice_id"],
                language=language,
                emotion=emotion,
                instruct=profile.get("instruct") or "",
                speed=speed,
                with_tag=with_tag,
            )
            duration = float(info.get("duration_sec") or 0.0)
        else:
            duration = _wav_duration(chunk_path)
        manifest.append(
            {
                "id": piece["id"],
                "text": piece["text"],
                "base_text": piece.get("base_text") or piece["text"],
                "edited": bool(piece.get("edited")),
                "pause": piece["pause"],
                "cache_key": key,
                "path": media_service.relative_path(settings, project, chunk_path),
                "duration_sec": round(duration, 3),
            }
        )
        chunk_paths.append(chunk_path)

    line_key = _cache_key(
        {**settings_key, "chunks": [piece["text"] for piece in pieces], "pause_ms": pause_ms}
    )
    if len(chunk_paths) == 1:
        # One chunk is the take: no join, so the cached file is the asset file.
        out_path = chunk_paths[0]
        duration = float(manifest[0]["duration_sec"] or 0.0)
    else:
        out_path = directory / f"line-{index:02d}-{line_key}.wav"
        try:
            duration = audio_join.join_wavs(chunk_paths, pause_ms, out_path)
        except audio_join.AudioJoinError:
            # Different WAV formats: fall back to one take of the whole line.
            out_path = directory / f"line-{index:02d}-{line_key}-single.wav"
            info = tts_service.speak(
                settings,
                text=text,
                out_path=out_path,
                voice=profile["voice_id"],
                language=language,
                emotion=emotion,
                instruct=profile.get("instruct") or "",
                speed=speed,
                with_tag=with_tag,
            )
            duration = float(info.get("duration_sec") or 0.0)
            manifest = [
                {
                    "id": "c1",
                    "text": text,
                    "base_text": text,
                    "edited": False,
                    "pause": "line",
                    "cache_key": line_key,
                    "path": media_service.relative_path(settings, project, out_path),
                    "duration_sec": round(duration, 3),
                }
            ]
    if duration <= 0:
        duration = _wav_duration(out_path)

    asset = media_service.register(
        settings,
        project,
        asset_type="voice_line",
        file_path=media_service.relative_path(settings, project, out_path),
        provider="voicestudio",
        model=profile["voice_name"],
        prompt=text,
        status="ready",
        scene_id=scene.id,
        character_id=line.character_id or "narrator",
        duration_sec=duration,
        options={
            "line_index": index,
            "character_name": speaker,
            "voice_id": profile["voice_id"],
            "voice_name": profile["voice_name"],
            "language": language,
            "emotion": emotion,
            "emotion_manual": bool(previous.get("emotion_manual")),
            "speed": speed,
            "offset": float(previous.get("offset") or 0.0) if keep_offset else 0.0,
            "trim_start": 0.0,
            "trim_end": duration,
            "source_duration": duration,
            "offset_manual": keep_offset,
            "source_text": line.text,
            "naturalized": accepted,
            "accepted_text": accepted_text,
            "chunks": manifest,
            "chunk_pause_ms": pause_ms,
            "cache_key": line_key,
            "text_hash": hashlib.sha256(text.encode("utf-8")).hexdigest(),
        },
    )
    # A regenerated line replaces the old take in the timeline, but the old
    # file stays on disk as an unapproved version.
    for old in media_service.list_assets(
        settings, project.id, asset_type="voice_line", scene_id=scene.id
    ):
        if old["id"] == asset["id"] or old["status"] != "approved":
            continue
        if int((old.get("settings") or {}).get("line_index", -1)) == index:
            media_service.set_status(settings, project.id, old["id"], "ready")
    return media_service.set_status(settings, project.id, asset["id"], "approved")


@router.patch("/scenes/{scene_id}/lines/{line_index}")
def update_line(
    project_id: str,
    scene_id: str,
    line_index: int,
    payload: LineUpdate,
    settings: Settings = Depends(get_settings),
) -> dict:
    project = _project(settings, project_id)
    document = _document(settings, project)
    scene = _scene(document, scene_id)
    _guard(settings, project.id, "narration", scene_id)
    if line_index < 0 or line_index >= len(scene.dialogue):
        raise HTTPException(status_code=404, detail="That dialogue line does not exist.")

    assets = _line_assets(settings, project.id, scene_id)
    asset = assets.get(line_index)
    if asset is None:
        raise HTTPException(status_code=404, detail="Generate this line first.")
    options = dict(asset.get("settings") or {})
    if payload.emotion is not None:
        options["emotion"] = payload.emotion
        options["emotion_manual"] = True
    if payload.speed is not None:
        options["speed"] = payload.speed
    if payload.offset is not None:
        options["offset"] = round(payload.offset, 3)
        options["offset_manual"] = True
    if payload.trim_start is not None:
        options["trim_start"] = round(payload.trim_start, 3)
    if payload.trim_end is not None:
        options["trim_end"] = round(payload.trim_end, 3)
    start = float(options.get("trim_start") or 0.0)
    end = float(options.get("trim_end") or 0.0)
    source = float(asset["duration_sec"] or 0.0)
    if source and end > source:
        end = source
        options["trim_end"] = round(source, 3)
    if end <= start:
        raise HTTPException(status_code=422, detail="Trim end must be after trim start.")

    updated = media_service.update_options(
        settings, project.id, asset["id"], options
    )
    # A longer trim or a new start can push later lines past the clip end.
    _fit_scene_offsets(settings, project, document, scene)
    refreshed = media_service.get_asset(settings, project.id, updated["id"])
    return {"asset": refreshed or updated}


@router.delete("/scenes/{scene_id}/lines/{line_index}")
def delete_line(
    project_id: str,
    scene_id: str,
    line_index: int,
    settings: Settings = Depends(get_settings),
) -> dict:
    project = _project(settings, project_id)
    document = _document(settings, project)
    scene = _scene(document, scene_id)
    _guard(settings, project.id, "narration", scene_id)
    if line_index < 0 or line_index >= len(scene.dialogue):
        raise HTTPException(status_code=404, detail="That dialogue line does not exist.")
    for asset in media_service.list_assets(
        settings, project.id, asset_type="voice_line", scene_id=scene_id
    ):
        if int((asset.get("settings") or {}).get("line_index", -1)) == line_index:
            media_service.delete(settings, project, asset["id"])
    _fit_scene_offsets(settings, project, document, scene)
    return {"deleted": True, "line_index": line_index}


# --------------------------------------------------------------------------- #
# Voice
# --------------------------------------------------------------------------- #

def _guard(settings: Settings, project_id: str, kind: str, target: str = "") -> None:
    """Refuse the change only if the asset's own lock is set."""
    try:
        lock_service.require_unlocked(settings, project_id, kind, target)
    except lock_service.LockedError as exc:
        raise HTTPException(status_code=423, detail=str(exc)) from exc


@router.get("/audio/providers")
def audio_providers(settings: Settings = Depends(get_settings)) -> dict:
    return {
        "tts_providers": tts_service.providers(settings),
        **sound_service.providers(settings),
        "sfx_kinds": [{"id": key, "name": value} for key, value in sound_service.SFX_KINDS.items()],
    }


@router.post("/scenes/{scene_id}/voice", status_code=status.HTTP_202_ACCEPTED)
def generate_voice(
    project_id: str,
    scene_id: str,
    payload: VoiceRequest,
    settings: Settings = Depends(get_settings),
) -> dict:
    project = _project(settings, project_id)
    document = _document(settings, project)
    scene = _scene(document, scene_id)
    _guard(settings, project.id, "narration", scene_id)
    provider = payload.provider.strip() or tts_service.default_provider(settings)
    available = {p["id"] for p in tts_service.providers(settings) if p["available"]}
    if provider not in available:
        raise HTTPException(
            status_code=409, detail=f"Voice provider '{provider}' is not available."
        )
    payload.provider = provider
    accepted = dialogue_drafts.accepted_texts(settings, project.id, scene)
    if not narration_service.scene_text(scene, document, accepted):
        raise HTTPException(status_code=409, detail="This scene has no dialogue or narration.")

    job_id = job_service.create_job(
        settings, project.id, "scene_voice", f"Voice for {scene_id} ({payload.provider})"
    )
    job_service.run_async(
        settings,
        job_id,
        lambda: narration_service.run_voice(
            settings, project, scene_id, payload.provider, payload.voice
        ),
    )
    return {"job_id": job_id, "status": "queued"}


class BatchVoiceChoice(BaseModel):
    provider: str = Field(default="", max_length=40)


class BatchVoiceRequest(BaseModel):
    provider: str = Field(default="", max_length=40)
    scene_ids: list[str] = Field(default_factory=list, max_length=60)
    choices: dict[str, BatchVoiceChoice] = Field(default_factory=dict, max_length=60)
    only_missing: bool = True


def _voice_choice(payload: BatchVoiceRequest, scene_id: str, fallback: str) -> str:
    choice = payload.choices.get(scene_id)
    return (choice.provider if choice and choice.provider else fallback)


def _has_voice(settings: Settings, project: Project, scene_id: str) -> bool:
    """Narration (or dialogue lines) that are approved or waiting for review."""
    for asset_type in ("narration", "voice_line"):
        for asset in media_service.list_assets(
            settings, project.id, asset_type=asset_type, scene_id=scene_id
        ):
            if asset["status"] in {"approved", "ready"}:
                return True
    return False


@router.post("/voices", status_code=status.HTTP_202_ACCEPTED)
def generate_all_voice(
    project_id: str,
    payload: BatchVoiceRequest,
    settings: Settings = Depends(get_settings),
) -> dict:
    """Voice every scene that speaks and has no narration yet, in one job.

    Scenes that are already voiced are skipped, so the batch is safe to repeat.
    """
    project = _project(settings, project_id)
    document = _document(settings, project)
    provider = payload.provider.strip() or tts_service.default_provider(settings)
    available = {p["id"] for p in tts_service.providers(settings) if p["available"]}
    if provider not in available:
        raise HTTPException(
            status_code=409, detail=f"Voice provider '{provider}' is not available."
        )
    for scene_id, choice in payload.choices.items():
        if choice.provider and choice.provider not in available:
            raise HTTPException(
                status_code=409,
                detail=f"Voice provider '{choice.provider}' for {scene_id} is not available.",
            )

    known = {scene.id for scene in document.scenes}
    if payload.scene_ids:
        unknown = [scene_id for scene_id in payload.scene_ids if scene_id not in known]
        if unknown:
            raise HTTPException(
                status_code=404, detail="Not in this story: " + ", ".join(unknown)
            )
        wanted = [scene for scene in document.scenes if scene.id in set(payload.scene_ids)]
    else:
        wanted = list(document.scenes)

    targets: list[str] = []
    skipped: list[dict] = []
    silent = voiced = 0
    for scene in wanted:
        accepted = dialogue_drafts.accepted_texts(settings, project.id, scene)
        if not narration_service.scene_text(scene, document, accepted):
            silent += 1
            skipped.append({"scene_id": scene.id, "reason": "has nothing to speak"})
            continue
        try:
            lock_service.require_unlocked(settings, project.id, "narration", scene.id)
        except lock_service.LockedError:
            skipped.append({"scene_id": scene.id, "reason": "the narration is locked"})
            continue
        if payload.only_missing and _has_voice(settings, project, scene.id):
            voiced += 1
            skipped.append({"scene_id": scene.id, "reason": "already voiced"})
            continue
        targets.append(scene.id)
    if not targets:
        if voiced:
            raise HTTPException(
                status_code=409, detail="Every scene that speaks is already voiced."
            )
        if silent:
            raise HTTPException(
                status_code=409, detail="No scene has dialogue or narration to voice."
            )
        raise HTTPException(status_code=409, detail="Nothing to voice in the selection.")

    mixed = any(choice.provider for choice in payload.choices.values())
    job_id = job_service.create_job(
        settings,
        project.id,
        "scene_voice",
        f"{len(targets)} scene voices ({'per-scene engines' if mixed else provider})",
    )
    job_service.run_async(
        settings,
        job_id,
        lambda: _run_voices(
            settings,
            project,
            provider,
            targets,
            {scene_id: _voice_choice(payload, scene_id, provider) for scene_id in targets},
        ),
    )
    return {
        "job_id": job_id,
        "status": "queued",
        "provider": provider,
        "scene_ids": targets,
        "skipped": skipped,
    }


def _run_voices(
    settings: Settings,
    project: Project,
    provider: str,
    scene_ids: list[str],
    choices: dict[str, str] | None = None,
) -> dict:
    """Voice the queued scenes, keeping earlier audio when one fails."""
    document = story_service.current_document(settings, project)
    if document is None:
        raise media_service.MediaError("Generate a story first.")
    def one(scene_id: str) -> dict:
        chosen = (choices or {}).get(scene_id, provider)
        result = narration_service.run_voice(settings, project, scene_id, chosen)
        return {"asset_id": result["asset_id"], "scene_id": scene_id, "url": result["url"]}

    succeeded, errors = job_service.run_parallel(
        settings,
        scene_ids,
        one,
        workers=settings.batch_workers,
        label="Voice",
    )
    created = [value for _, value in succeeded]
    failed: list[dict] = []
    for scene_id, exc in errors:
        # One stubborn scene must not throw away the audio already made; the
        # failures come back in the job result for a retry.
        if not isinstance(
            exc, (tts_service.TTSUnavailable, media_service.MediaError, OSError)
        ):
            raise exc
        failed.append({"scene_id": scene_id, "error": str(exc)[:300]})
    if not created:
        detail = "; ".join(f"{item['scene_id']}: {item['error']}" for item in failed)[:800]
        raise tts_service.TTSUnavailable("No scene could be voiced: " + detail)
    return {"count": len(created), "assets": created, "failed": failed}


@router.post("/scenes/{scene_id}/voice/upload")
async def upload_voice(
    project_id: str,
    scene_id: str,
    request: Request,
    filename: str = Query(..., min_length=1, max_length=160),
    settings: Settings = Depends(get_settings),
) -> dict:
    """Import a recording (raw body) as this scene's narration."""
    project = _project(settings, project_id)
    document = _document(settings, project)
    _scene(document, scene_id)
    _guard(settings, project.id, "narration", scene_id)

    suffix = Path(filename).suffix.lower()
    if suffix not in AUDIO_SUFFIXES:
        raise HTTPException(
            status_code=415,
            detail="Use a WAV, MP3, M4A, AAC, AIFF, FLAC or OGG audio file.",
        )
    body = await request.body()
    if not body:
        raise HTTPException(status_code=400, detail="Empty upload.")
    limit = settings.max_upload_mb * 1024 * 1024
    if len(body) > limit:
        raise HTTPException(
            status_code=413, detail=f"File is larger than {settings.max_upload_mb} MB."
        )

    directory = media_service.scene_dir(settings, project, scene_id)
    path = directory / f"voice-import-{uuid.uuid4().hex[:8]}{suffix}"
    path.write_bytes(body)
    try:
        info = ffmpeg_service.probe(path)
    except ffmpeg_service.FFmpegError:
        path.unlink(missing_ok=True)
        raise HTTPException(status_code=415, detail="That file is not readable audio.") from None
    if not info.get("has_audio"):
        path.unlink(missing_ok=True)
        raise HTTPException(status_code=415, detail="That file has no audio track.")

    asset = media_service.register(
        settings,
        project,
        asset_type="narration",
        file_path=media_service.relative_path(settings, project, path),
        provider="upload",
        model="user-recording",
        prompt=f"Imported narration for {scene_id}",
        status="ready",
        scene_id=scene_id,
        duration_sec=info.get("duration_sec"),
        options={"imported": True},
    )
    approved = media_service.approve(settings, project.id, asset["id"])
    narration_service.maybe_audio_ready(settings, project, document)
    return approved


# --------------------------------------------------------------------------- #
# Subtitles
# --------------------------------------------------------------------------- #

@router.get("/scenes/{scene_id}/subtitles")
def get_subtitles(
    project_id: str, scene_id: str, settings: Settings = Depends(get_settings)
) -> dict:
    project = _project(settings, project_id)
    document = _document(settings, project)
    _scene(document, scene_id)
    assets = [
        asset
        for asset in media_service.list_assets(settings, project.id, asset_type="subtitle", scene_id=scene_id)
    ]
    asset = next((item for item in assets if item["status"] == "approved"), assets[0] if assets else None)
    if asset is None:
        return {"asset": None, "text": ""}
    path = media_service.absolute_path(settings, project, asset["file_path"])
    text = path.read_text(encoding="utf-8") if path.is_file() else ""
    return {"asset": asset, "text": text}


@router.post("/scenes/{scene_id}/subtitles")
def generate_subtitles(
    project_id: str,
    scene_id: str,
    payload: SubtitleRequest | None = None,
    settings: Settings = Depends(get_settings),
) -> dict:
    project = _project(settings, project_id)
    document = _document(settings, project)
    scene = _scene(document, scene_id)
    durations = assembly_service.scene_durations(settings, project, document)
    duration = (payload.duration if payload else None) or durations.get(scene_id, 5.0)
    line_timings = assembly_service.scene_line_timings(
        settings, project.id, scene.id, duration
    )
    accepted = dialogue_drafts.accepted_texts(settings, project.id, scene)
    text = subtitle_service.scene_srt(
        document, scene, duration, line_timings, accepted=accepted
    )
    if not text.strip():
        raise HTTPException(
            status_code=409, detail="This scene has no dialogue or narration for subtitles."
        )
    return narration_service.store_subtitles(settings, project, scene_id, text, provider="generated")


@router.put("/scenes/{scene_id}/subtitles")
def save_subtitles(
    project_id: str,
    scene_id: str,
    payload: SubtitleEdit,
    settings: Settings = Depends(get_settings),
) -> dict:
    project = _project(settings, project_id)
    document = _document(settings, project)
    _scene(document, scene_id)
    if not subtitle_service.looks_like_srt(payload.text):
        raise HTTPException(
            status_code=422,
            detail="Subtitle text must contain at least one '00:00:00,000 --> …' cue.",
        )
    return narration_service.store_subtitles(
        settings, project, scene_id, payload.text, provider="user", model="manual-edit"
    )


class BatchSubtitleRequest(BaseModel):
    scene_ids: list[str] = Field(default_factory=list, max_length=60)
    only_missing: bool = True


@router.post("/subtitles")
def generate_all_subtitles(
    project_id: str,
    payload: BatchSubtitleRequest,
    settings: Settings = Depends(get_settings),
) -> dict:
    """Write subtitles for every scene that has none yet (text only, so synchronous)."""
    project = _project(settings, project_id)
    document = _document(settings, project)

    known = {scene.id for scene in document.scenes}
    if payload.scene_ids:
        unknown = [scene_id for scene_id in payload.scene_ids if scene_id not in known]
        if unknown:
            raise HTTPException(
                status_code=404, detail="Not in this story: " + ", ".join(unknown)
            )
        wanted = [scene for scene in document.scenes if scene.id in set(payload.scene_ids)]
    else:
        wanted = list(document.scenes)

    durations = assembly_service.scene_durations(settings, project, document)
    created: list[str] = []
    skipped: list[dict] = []
    for scene in wanted:
        subtitles = media_service.list_assets(
            settings, project.id, asset_type="subtitle", scene_id=scene.id
        )
        if payload.only_missing and any(
            asset["status"] in {"approved", "ready"} for asset in subtitles
        ):
            skipped.append({"scene_id": scene.id, "reason": "already has subtitles"})
            continue
        duration = durations.get(scene.id, 5.0)
        line_timings = assembly_service.scene_line_timings(
            settings, project.id, scene.id, duration
        )
        accepted = dialogue_drafts.accepted_texts(settings, project.id, scene)
        text = subtitle_service.scene_srt(
            document, scene, duration, line_timings, accepted=accepted
        )
        if not text.strip():
            skipped.append({"scene_id": scene.id, "reason": "has nothing to subtitle"})
            continue
        narration_service.store_subtitles(settings, project, scene.id, text, provider="generated")
        created.append(scene.id)
    if not created:
        raise HTTPException(
            status_code=409,
            detail="Every selected scene already has subtitles or nothing to subtitle.",
        )
    return {"count": len(created), "scene_ids": created, "skipped": skipped}


# --------------------------------------------------------------------------- #
# Music bed
# --------------------------------------------------------------------------- #

@router.get("/music")
def list_music(project_id: str, settings: Settings = Depends(get_settings)) -> dict:
    project = _project(settings, project_id)
    tracks = media_service.list_assets(settings, project.id, asset_type="music")
    approved = next((track for track in tracks if track["status"] == "approved"), None)
    effects = media_service.list_assets(settings, project.id, asset_type="sfx")
    return {
        "tracks": tracks,
        "approved": approved,
        "music_providers": sound_service.providers(settings)["music_providers"],
        "sfx_kinds": [{"id": key, "name": value} for key, value in sound_service.SFX_KINDS.items()],
        "sfx_count": len(effects),
    }


@router.post("/music", status_code=status.HTTP_202_ACCEPTED)
def generate_music(
    project_id: str, payload: MusicRequest, settings: Settings = Depends(get_settings)
) -> dict:
    project = _project(settings, project_id)
    _guard(settings, project.id, "soundtrack")
    payload.provider = sound_service.normalise_provider(payload.provider)
    if payload.provider not in sound_service.available_ids("music_providers"):
        raise HTTPException(
            status_code=409, detail=f"Music provider '{payload.provider}' is not available."
        )
    job_id = job_service.create_job(
        settings, project.id, "project_music", f"Music bed ({payload.provider})"
    )
    job_service.run_async(
        settings,
        job_id,
        lambda: narration_service.run_music(
            settings, project, payload.provider, payload.style, payload.duration
        ),
    )
    return {"job_id": job_id, "status": "queued"}


@router.post("/music/upload")
async def upload_music(
    project_id: str,
    request: Request,
    filename: str = Query(..., min_length=1, max_length=160),
    settings: Settings = Depends(get_settings),
) -> dict:
    """Import a music track (raw body) and make it the bed for this project."""
    project = _project(settings, project_id)
    _guard(settings, project.id, "soundtrack")
    suffix = Path(filename).suffix.lower()
    if suffix not in AUDIO_SUFFIXES:
        raise HTTPException(
            status_code=415,
            detail="Use a WAV, MP3, M4A, AAC, AIFF, FLAC or OGG audio file.",
        )
    body = await request.body()
    if not body:
        raise HTTPException(status_code=400, detail="Empty upload.")
    if len(body) > settings.max_upload_mb * 1024 * 1024:
        raise HTTPException(
            status_code=413, detail=f"File is larger than {settings.max_upload_mb} MB."
        )

    directory = media_service.project_root(settings, project) / "audio"
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"music-import-{uuid.uuid4().hex[:8]}{suffix}"
    path.write_bytes(body)
    try:
        info = ffmpeg_service.probe(path)
    except ffmpeg_service.FFmpegError:
        path.unlink(missing_ok=True)
        raise HTTPException(status_code=415, detail="That file is not readable audio.") from None
    if not info.get("has_audio"):
        path.unlink(missing_ok=True)
        raise HTTPException(status_code=415, detail="That file has no audio track.")

    asset = media_service.register(
        settings,
        project,
        asset_type="music",
        file_path=media_service.relative_path(settings, project, path),
        provider="upload",
        model="user-track",
        prompt=f"Imported music: {Path(filename).name}",
        status="ready",
        duration_sec=info.get("duration_sec"),
        options={"imported": True},
    )
    return media_service.approve(settings, project.id, asset["id"])


# --------------------------------------------------------------------------- #
# Per-scene sound effects
# --------------------------------------------------------------------------- #

@router.get("/scenes/{scene_id}/sfx")
def list_sfx(
    project_id: str, scene_id: str, settings: Settings = Depends(get_settings)
) -> dict:
    project = _project(settings, project_id)
    assets = media_service.list_assets(
        settings, project.id, asset_type="sfx", scene_id=scene_id
    )
    approved = next((asset for asset in assets if asset["status"] == "approved"), None)
    return {
        "assets": assets,
        "approved": approved,
        "sfx_providers": sound_service.providers(settings)["sfx_providers"],
        "sfx_kinds": [{"id": key, "name": value} for key, value in sound_service.SFX_KINDS.items()],
    }


@router.post("/scenes/{scene_id}/sfx", status_code=status.HTTP_202_ACCEPTED)
def generate_sfx(
    project_id: str,
    scene_id: str,
    payload: SfxRequest,
    settings: Settings = Depends(get_settings),
) -> dict:
    project = _project(settings, project_id)
    document = _document(settings, project)
    _scene(document, scene_id)
    payload.provider = sound_service.normalise_provider(payload.provider)
    if payload.provider not in sound_service.available_ids("sfx_providers"):
        raise HTTPException(
            status_code=409, detail=f"Sound-effect provider '{payload.provider}' is not available."
        )
    job_id = job_service.create_job(
        settings, project.id, "scene_sfx", f"Sound effect for {scene_id} ({payload.kind})"
    )
    job_service.run_async(
        settings, job_id, lambda: _run_sfx(settings, project, scene_id, payload)
    )
    return {"job_id": job_id, "status": "queued"}


def _run_sfx(
    settings: Settings, project: Project, scene_id: str, payload: SfxRequest
) -> dict:
    directory = media_service.scene_dir(settings, project, scene_id)
    out_path = directory / f"sfx-{uuid.uuid4().hex[:8]}.wav"
    info = sound_service.generate_sfx(out_path, payload.kind)
    asset = media_service.register(
        settings,
        project,
        asset_type="sfx",
        file_path=media_service.relative_path(settings, project, out_path),
        provider=info.get("provider") or payload.provider,
        model=f"synth-{info.get('kind')}",
        prompt=payload.kind,
        status="ready",
        scene_id=scene_id,
        duration_sec=info.get("duration_sec"),
        options={
            "kind": info.get("kind"),
            "mean_db": info.get("mean_db"),
            "max_db": info.get("max_db"),
        },
    )
    return {
        "asset_id": asset["id"],
        "url": asset["url"],
        "scene_id": scene_id,
        "duration_sec": asset["duration_sec"],
        "max_db": info.get("max_db"),
    }


@router.post("/scenes/{scene_id}/sfx/upload")
async def upload_sfx(
    project_id: str,
    scene_id: str,
    request: Request,
    filename: str = Query(..., min_length=1, max_length=160),
    settings: Settings = Depends(get_settings),
) -> dict:
    project = _project(settings, project_id)
    document = _document(settings, project)
    _scene(document, scene_id)
    suffix = Path(filename).suffix.lower()
    if suffix not in AUDIO_SUFFIXES:
        raise HTTPException(
            status_code=415,
            detail="Use a WAV, MP3, M4A, AAC, AIFF, FLAC or OGG audio file.",
        )
    body = await request.body()
    if not body:
        raise HTTPException(status_code=400, detail="Empty upload.")
    if len(body) > settings.max_upload_mb * 1024 * 1024:
        raise HTTPException(
            status_code=413, detail=f"File is larger than {settings.max_upload_mb} MB."
        )

    directory = media_service.scene_dir(settings, project, scene_id)
    path = directory / f"sfx-import-{uuid.uuid4().hex[:8]}{suffix}"
    path.write_bytes(body)
    try:
        info = ffmpeg_service.probe(path)
    except ffmpeg_service.FFmpegError:
        path.unlink(missing_ok=True)
        raise HTTPException(status_code=415, detail="That file is not readable audio.") from None
    if not info.get("has_audio"):
        path.unlink(missing_ok=True)
        raise HTTPException(status_code=415, detail="That file has no audio track.")

    asset = media_service.register(
        settings,
        project,
        asset_type="sfx",
        file_path=media_service.relative_path(settings, project, path),
        provider="upload",
        model="user-effect",
        prompt=f"Imported effect: {Path(filename).name}",
        status="ready",
        scene_id=scene_id,
        duration_sec=info.get("duration_sec"),
        options={"imported": True},
    )
    return media_service.approve(settings, project.id, asset["id"])


@router.get("/subtitles.srt")
def project_subtitles(project_id: str, settings: Settings = Depends(get_settings)) -> dict:
    """The whole-story SRT (uses scene edits where they exist)."""
    project = _project(settings, project_id)
    document = _document(settings, project)
    durations = assembly_service.scene_durations(settings, project, document)
    blocks: list[str] = []
    index = 1
    offset = 0.0
    for scene in document.scenes:
        duration = durations.get(scene.id, 5.0)
        line_timings = assembly_service.scene_line_timings(
            settings, project.id, scene.id, duration
        )
        asset = next(
            (
                item
                for item in media_service.list_assets(
                    settings, project.id, asset_type="subtitle", scene_id=scene.id
                )
                if item["status"] == "approved"
            ),
            None,
        )
        # Only hand-edited subtitles win. Generated ones predate the current
        # voice timing, so rebuild them from the line takes instead.
        text = ""
        if asset is not None and asset["provider"] == "user":
            path = media_service.absolute_path(settings, project, asset["file_path"])
            if path.is_file():
                text = subtitle_service.shift_srt(
                    path.read_text(encoding="utf-8"), offset
                )
        if not text.strip():
            text = subtitle_service.scene_srt(
                document, scene, duration, line_timings, offset
            )
        for block in text.strip().split("\n\n"):
            lines = block.strip().splitlines()
            if len(lines) < 2:
                continue
            blocks.append(f"{index}\n" + "\n".join(lines[1:]))
            index += 1
        offset += duration
    combined = "\n".join(blocks) + ("\n" if blocks else "")
    return {"language": document.language, "srt": combined, "scenes": len(document.scenes)}


@router.post("/scenes/{scene_id}/audio/assemble", status_code=status.HTTP_202_ACCEPTED)
def assemble_scene_audio(
    project_id: str,
    scene_id: str,
    settings: Settings = Depends(get_settings),
) -> dict:
    """Assemble the scene's approved line takes into one WAV, as a job."""
    project = _project(settings, project_id)
    document = _document(settings, project)
    scene = _scene(document, scene_id)
    approved = [
        asset
        for asset in _line_assets(settings, project.id, scene.id).values()
        if asset["status"] == "approved"
    ]
    if not approved:
        raise HTTPException(
            status_code=409,
            detail="Voice the dialogue lines first; there are no approved takes.",
        )
    job_id = job_service.create_job(
        settings, project.id, "scene_audio", f"Scene audio for {scene_id}"
    )
    job_service.run_async(
        settings, job_id, lambda: _run_scene_audio(settings, project, scene_id)
    )
    return {"job_id": job_id, "status": "queued"}


def _run_scene_audio(settings: Settings, project: Project, scene_id: str) -> dict:
    document = story_service.current_document(settings, project)
    if document is None:
        raise media_service.MediaError("Generate a story first.")
    scene = _scene(document, scene_id)
    # Fitted starts (and the project's pause profile) are the timeline.
    _fit_scene_offsets(settings, project, document, scene)
    approved = [
        asset
        for asset in _line_assets(settings, project.id, scene.id).values()
        if asset["status"] == "approved"
    ]
    if not approved:
        raise media_service.MediaError("There are no approved dialogue takes to assemble.")
    entries = audio_assembly.line_entries(settings, project, approved)
    pause_ms = project_settings.get_int(settings, project.id, "pause_line_ms")
    normalize = bool(
        project_settings.get_int(settings, project.id, "normalize_scene_audio")
    )
    key = audio_assembly.assemble_key(entries, pause_ms, normalize)

    current = media_service.approved_for_scene(
        settings, project.id, scene.id, "scene_audio"
    )
    if current is not None:
        options = current.get("settings") or {}
        root = media_service.project_root(settings, project)
        if (
            options.get("assemble_key") == key
            and (root / current["file_path"]).exists()
        ):
            return {
                "asset_id": current["id"],
                "url": current["url"],
                "duration_sec": current["duration_sec"],
                "reused": True,
            }

    directory = media_service.scene_dir(settings, project, scene.id)
    out_path = directory / f"scene-audio-{key}.wav"
    duration = audio_assembly.assemble_scene(
        settings, project, entries, out_path, normalize=normalize
    )
    asset = media_service.register(
        settings,
        project,
        asset_type="scene_audio",
        file_path=media_service.relative_path(settings, project, out_path),
        provider="ffmpeg",
        model="pcm_s16le",
        prompt="; ".join(
            str(entry.get("line_index", "")) for entry in entries
        ),
        status="ready",
        scene_id=scene.id,
        duration_sec=duration,
        options={
            "assemble_key": key,
            "pause_ms": pause_ms,
            "normalize": normalize,
            "line_count": len(entries),
            "offsets": {
                str(entry["line_index"]): round(float(entry["offset"]), 3)
                for entry in entries
            },
        },
    )
    for old in media_service.list_assets(
        settings, project.id, asset_type="scene_audio", scene_id=scene.id
    ):
        if old["id"] == asset["id"] or old["status"] != "approved":
            continue
        media_service.set_status(settings, project.id, old["id"], "ready")
    asset = media_service.set_status(settings, project.id, asset["id"], "approved")
    return {
        "asset_id": asset["id"],
        "url": asset["url"],
        "duration_sec": asset["duration_sec"],
        "reused": False,
    }


@router.get("/scenes/{scene_id}/audio")
def get_scene_audio(
    project_id: str,
    scene_id: str,
    settings: Settings = Depends(get_settings),
) -> dict:
    """The current scene audio take: approved first, otherwise the newest."""
    project = _project(settings, project_id)
    document = _document(settings, project)
    scene = _scene(document, scene_id)
    assets = media_service.list_assets(
        settings, project.id, asset_type="scene_audio", scene_id=scene.id
    )
    chosen = next((asset for asset in assets if asset["status"] == "approved"), None)
    if chosen is None and assets:
        chosen = assets[0]
    if chosen is None:
        raise HTTPException(status_code=404, detail="This scene audio is not assembled yet.")
    return {
        "asset_id": chosen["id"],
        "url": chosen["url"],
        "duration_sec": chosen["duration_sec"],
        "settings": chosen.get("settings") or {},
        "status": chosen["status"],
    }
