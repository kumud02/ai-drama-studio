"""Narration, scene subtitles and the music bed.

These are the job bodies behind the audio endpoints, kept here so production can
run the voice, subtitle and music stages without importing the audio router.
"""

from __future__ import annotations

import re
import uuid

from ..config import Settings
from ..models.project import Project
from ..models.story import Scene, StoryDocument
from . import (
    assembly_service,
    dialogue_drafts,
    media_service,
    production_service,
    sound_service,
    story_service,
    tts_service,
    voice_profile_service,
)

_STAGE_DIRECTION = re.compile(r"^\s*\([^)]*\)\s*")


def spoken(text: str) -> str:
    """Drop acting notes like "(Whispering)" that TTS would otherwise read aloud."""
    return _STAGE_DIRECTION.sub("", text).strip()


def scene_text(
    scene: Scene, document: StoryDocument, accepted: dict[int, str] | None = None
) -> str:
    """Text spoken in the scene: dialogue without speaker labels, then narration.

    An accepted spoken draft replaces its line while it still matches the
    approved screenplay; `accepted` comes from `dialogue_drafts.accepted_texts`.
    """
    accepted = accepted or {}
    lines = [
        line_text
        for index, line in enumerate(scene.dialogue)
        if (line_text := spoken(accepted.get(index) or line.text))
    ]
    if scene.narration.strip():
        lines.append(scene.narration.strip())
    return "\n".join(lines).strip()


def maybe_audio_ready(settings: Settings, project: Project, document: StoryDocument) -> None:
    narration = {
        asset["scene_id"]
        for asset_type in ("narration", "voice_line")
        for asset in media_service.list_assets(settings, project.id, asset_type=asset_type)
        if asset["status"] == "approved"
    }
    subtitles = {
        asset["scene_id"]
        for asset in media_service.list_assets(settings, project.id, asset_type="subtitle")
        if asset["status"] == "approved"
    }
    if all(scene.id in narration or scene.id in subtitles for scene in document.scenes):
        media_service.forward_stage(settings, project, "AUDIO_READY")


def _scene(document: StoryDocument, scene_id: str) -> Scene:
    scene = next((item for item in document.scenes if item.id == scene_id), None)
    if scene is None:
        raise media_service.MediaError(f"Scene {scene_id} is not in the current story.")
    return scene


def run_voice(
    settings: Settings,
    project: Project,
    scene_id: str,
    provider: str = "",
    voice: str = "",
) -> dict:
    """Narrate one scene with a designed narrator voice (or the chosen engine)."""
    document = story_service.current_document(settings, project)
    if document is None:
        raise media_service.MediaError("Generate a story first.")
    scene = _scene(document, scene_id)
    accepted = dialogue_drafts.accepted_texts(settings, project.id, scene)
    text = scene_text(scene, document, accepted)
    if not text:
        raise media_service.MediaError("This scene has no dialogue or narration to speak.")

    durations = assembly_service.scene_durations(settings, project, document)
    directory = media_service.scene_dir(settings, project, scene_id)
    out_path = directory / f"voice-{uuid.uuid4().hex[:8]}.wav"
    chosen = provider or tts_service.default_provider(settings)
    chosen_voice = voice
    if chosen == "voicestudio" and not chosen_voice:
        # Whole-scene narration is read by a designed narrator, never a
        # character's voice: the two must not sound like the same person.
        chosen_voice = voice_profile_service.ensure_narrator_profile(
            settings, project, document
        )["voice_id"]
    emotion = tts_service.emotion_for(scene.emotion)
    pace = tts_service.clamp_pace(
        float(tts_service.emotion_preset(emotion)["speed"])
        * tts_service.pace_for(scene.emotion)
    )
    info = tts_service.narrate(
        settings,
        chosen,
        # The stored prompt stays the raw text (so a run can reuse it); only the
        # engine hears the line breaks and the pauses they create.
        text=tts_service.paused_text(text),
        language=document.language,
        out_path=out_path,
        scene_duration=durations.get(scene_id, 5.0),
        voice=chosen_voice,
        emotion=emotion,
        speed=pace,
    )
    asset = media_service.register(
        settings,
        project,
        asset_type="narration",
        file_path=media_service.relative_path(settings, project, out_path),
        provider=chosen,
        model=info.get("voice", ""),
        prompt=text,
        status="ready",
        scene_id=scene_id,
        duration_sec=info.get("duration_sec"),
        options={
            "silent": info.get("silent", False),
            "language": info.get("language", document.language),
            "fit_speed": info.get("fit_speed", 1.0),
            "emotion": emotion,
            "speed": pace,
            "voice_id": chosen_voice,
        },
    )
    asset = production_service.stamp(
        settings,
        project.id,
        asset,
        production_service.voice_inputs(
            text=text,
            provider=chosen,
            model=info.get("voice", ""),
            voice=chosen_voice or "",
            language=document.language,
            speed=info.get("fit_speed", 1.0),
            silent=info.get("silent", False),
        ),
    )
    maybe_audio_ready(settings, project, document)
    return {
        "asset_id": asset["id"],
        "url": asset["url"],
        "scene_id": scene_id,
        "duration_sec": asset["duration_sec"],
        "provider": chosen,
        "silent": info.get("silent", False),
        "language": info.get("language", document.language),
        "fit_speed": info.get("fit_speed", 1.0),
    }


def store_subtitles(
    settings: Settings,
    project: Project,
    scene_id: str,
    text: str,
    provider: str,
    model: str = "srt",
) -> dict:
    """Write one scene's SRT, register it and approve it."""
    directory = media_service.scene_dir(settings, project, scene_id)
    path = directory / f"subtitles-{uuid.uuid4().hex[:8]}.srt"
    path.write_text(text, encoding="utf-8")
    asset = media_service.register(
        settings,
        project,
        asset_type="subtitle",
        file_path=media_service.relative_path(settings, project, path),
        provider=provider,
        model=model,
        prompt=f"Subtitles for {scene_id}",
        status="ready",
        scene_id=scene_id,
        options={"cues": text.count("-->")},
    )
    approved = media_service.approve(settings, project.id, asset["id"])
    document = story_service.current_document(settings, project)
    scene = (
        next((item for item in document.scenes if item.id == scene_id), None)
        if document
        else None
    )
    approved = production_service.stamp(
        settings,
        project.id,
        approved,
        production_service.subtitle_inputs(
            text=text,
            provider=provider,
            model=model,
            scene_hash=(
                production_service.scene_hash(scene)
                if scene is not None and provider != "user"
                else ""
            ),
        ),
    )
    if document is not None:
        maybe_audio_ready(settings, project, document)
    return {"asset": approved, "text": text}


def run_music(
    settings: Settings,
    project: Project,
    provider: str = "mock",
    style: str = "",
    duration: float | None = None,
) -> dict:
    """Synthesize one music bed for the project."""
    length = duration or max(10.0, min(float(project.target_duration_sec), 600.0))
    directory = media_service.project_root(settings, project) / "audio"
    out_path = directory / f"music-{uuid.uuid4().hex[:8]}.wav"
    info = sound_service.generate_music(out_path, style, length)
    asset = media_service.register(
        settings,
        project,
        asset_type="music",
        file_path=media_service.relative_path(settings, project, out_path),
        provider=info.get("provider") or provider,
        model="synth-pad",
        prompt=style.strip() or "default bed",
        status="ready",
        duration_sec=info.get("duration_sec"),
        options={
            "style": style.strip(),
            "root_hz": info.get("root_hz"),
            "mean_db": info.get("mean_db"),
            "max_db": info.get("max_db"),
        },
    )
    asset = production_service.stamp(
        settings,
        project.id,
        asset,
        production_service.music_inputs(
            style=style.strip() or "default bed",
            duration_sec=info.get("duration_sec") or length,
            auto=False,
        ),
    )
    return {
        "asset_id": asset["id"],
        "url": asset["url"],
        "duration_sec": asset["duration_sec"],
        "max_db": info.get("max_db"),
    }
