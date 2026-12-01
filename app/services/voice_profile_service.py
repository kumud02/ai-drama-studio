"""Saved voice profiles for characters and the narrator.

A profile is one row in `voice_profiles`: the designed or cloned VoiceStudio
voice, its language and the settings each line is spoken with. Both the audio
endpoints and the narration job body resolve voices through this module.
"""

from __future__ import annotations

import re

from ..config import Settings
from ..database import get_db, utcnow
from ..models.project import Project
from ..models.story import StoryCharacter, StoryDocument
from . import tts_service


def profile(settings: Settings, project_id: str, character_id: str) -> dict | None:
    with get_db(settings) as conn:
        row = conn.execute(
            "SELECT * FROM voice_profiles WHERE project_id = ? AND character_id = ?",
            (project_id, character_id),
        ).fetchone()
    return dict(row) if row else None


def profile_public(row: dict) -> dict:
    return {
        "character_id": row["character_id"],
        "provider": row["provider"],
        "voice_id": row["voice_id"],
        "voice_name": row["voice_name"],
        "language": row["language"],
        "description": row["description"],
        "instruct": row["instruct"],
        "emotion": row["emotion"],
        "speed": row["speed"],
        "has_reference": bool(row.get("reference_path")),
    }


def upsert_profile(
    settings: Settings, project_id: str, character_id: str, **values
) -> dict:
    now = utcnow()
    existing = profile(settings, project_id, character_id)
    fields = {
        "provider": "voicestudio",
        "voice_id": "",
        "voice_name": "",
        "language": "",
        "description": "",
        "instruct": "",
        "emotion": "neutral",
        "speed": 1.0,
        "reference_path": "",
    }
    if existing is not None:
        # A new voice/clip must not silently reset the character's settings.
        fields.update({key: existing[key] for key in fields})
    fields.update({key: value for key, value in values.items() if value is not None})
    with get_db(settings) as conn:
        conn.execute(
            """
            INSERT INTO voice_profiles
                (project_id, character_id, provider, voice_id, voice_name, language,
                 description, instruct, emotion, speed, reference_path,
                 created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(project_id, character_id) DO UPDATE SET
                provider = excluded.provider,
                voice_id = excluded.voice_id,
                voice_name = excluded.voice_name,
                language = excluded.language,
                description = excluded.description,
                instruct = excluded.instruct,
                emotion = excluded.emotion,
                speed = excluded.speed,
                reference_path = excluded.reference_path,
                updated_at = excluded.updated_at
            """,
            (
                project_id,
                character_id,
                fields["provider"],
                fields["voice_id"],
                fields["voice_name"],
                fields["language"],
                fields["description"],
                fields["instruct"],
                fields["emotion"],
                fields["speed"],
                fields["reference_path"],
                now,
                now,
            ),
        )
    row = profile(settings, project_id, character_id)
    assert row is not None
    return row


# VoiceStudio voice design matches a fixed vocabulary; anything else is an
# error. These are the English attributes it accepts.
_VOICE_ATTRS = (
    "american accent",
    "australian accent",
    "british accent",
    "canadian accent",
    "chinese accent",
    "indian accent",
    "japanese accent",
    "korean accent",
    "portuguese accent",
    "russian accent",
    "child",
    "elderly",
    "female",
    "high pitch",
    "low pitch",
    "male",
    "middle-aged",
    "moderate pitch",
    "teenager",
    "very high pitch",
    "very low pitch",
    "whisper",
    "young adult",
)


def voice_description(character: StoryCharacter) -> str:
    bits = [
        character.name,
        character.role,
        character.gender,
        character.age,
        character.voice_notes,
        character.speech_style,
        character.personality,
    ]
    detail = ". ".join(bit.strip().rstrip(".") for bit in bits if bit.strip())
    return detail or f"A natural cinematic voice for {character.name or character.id}."


def auto_design(character: StoryCharacter) -> str:
    """Map the story's prose onto the attributes VoiceStudio can design."""
    text = " ".join(
        [
            character.role,
            character.personality,
            character.voice_notes,
            character.appearance,
            character.gender,
            character.age,
            character.speech_style,
        ]
    ).lower()
    gender = (
        "female"
        if re.search(r"\b(woman|female|girl|mother|sister|wife|daughter|she|her)\b", text)
        else "male"
    )
    if re.search(r"\b(child|boy|girl|little)\b", text):
        age = "child"
    elif re.search(r"\b(teen|teenager|adolescent)\b", text):
        age = "teenager"
    elif re.search(r"\b(old|elder|elderly|grandmother|grandfather)\b", text):
        age = "elderly"
    elif re.search(r"\b(middle-aged|middle aged)\b", text):
        age = "middle-aged"
    else:
        age = "young adult"
    pitch = (
        "low pitch"
        if re.search(r"\b(deep|low|gravel|rasp)\b", text)
        else "high pitch"
        if re.search(r"\b(high|bright|light)\b", text)
        else "moderate pitch"
    )
    return f"{gender}, {age}, {pitch}"


_AGE_ATTRS = {"child", "teenager", "young adult", "middle-aged", "elderly"}
_PITCH_ATTRS = {"very low pitch", "low pitch", "moderate pitch", "high pitch", "very high pitch"}
_ACCENT_ATTRS = {attr for attr in _VOICE_ATTRS if attr.endswith("accent")}


def clean_attrs(found: list[str]) -> list[str]:
    """Drop substring artefacts ("male" inside "female") and conflicts.

    VoiceStudio rejects contradictory descriptions, so keep the first gender,
    one age, one pitch and one accent in the order the user wrote them.
    """
    attrs = list(dict.fromkeys(found))
    if "female" in attrs:
        attrs = [attr for attr in attrs if attr != "male"]
    cleaned: list[str] = []
    seen_age = seen_pitch = seen_accent = False
    for attr in attrs:
        if attr in _AGE_ATTRS:
            if seen_age:
                continue
            seen_age = True
        elif attr in _PITCH_ATTRS:
            if seen_pitch:
                continue
            seen_pitch = True
        elif attr in _ACCENT_ATTRS:
            if seen_accent:
                continue
            seen_accent = True
        cleaned.append(attr)
    return cleaned


def design_text(description: str, character: StoryCharacter) -> str:
    lower = (description or "").lower()
    ordered = sorted((lower.find(attr), attr) for attr in _VOICE_ATTRS if attr in lower)
    found = clean_attrs([attr for _, attr in ordered])
    return ", ".join(found) or auto_design(character)


def character_language(document: StoryDocument, character_id: str, fallback: str) -> str:
    """The language a character actually speaks in, not the project's setting.

    A story set in Kathmandu can carry Devanagari lines while the project is
    marked English; designing that character's voice as English makes every
    line sound wrong.
    """
    for scene in document.scenes:
        for line in scene.dialogue:
            if line.character_id == character_id and line.text.strip():
                return tts_service.detect_language(line.text, fallback)
    return fallback


def narration_language(document: StoryDocument) -> str:
    for scene in document.scenes:
        if scene.narration.strip():
            return tts_service.detect_language(scene.narration, document.language)
    return document.language


def ensure_profile(
    settings: Settings,
    project: Project,
    document: StoryDocument,
    character: StoryCharacter,
) -> dict:
    existing = profile(settings, project.id, character.id)
    if existing is not None:
        return existing
    language = character_language(document, character.id, document.language)
    description = voice_description(character)
    created = tts_service.design_voice(
        settings,
        name=f"{character.name or character.id} · {project.id[:6]}",
        description=design_text(description, character),
        language=language,
    )
    return upsert_profile(
        settings,
        project.id,
        character.id,
        voice_id=created["id"],
        voice_name=created["name"],
        language=language,
        description=description,
    )


def ensure_narrator_profile(
    settings: Settings, project: Project, document: StoryDocument
) -> dict:
    existing = profile(settings, project.id, "narrator")
    if existing is not None:
        return existing
    description = "A warm, low, cinematic narrator. Unhurried pace, intimate presence."
    language = narration_language(document)
    created = tts_service.design_voice(
        settings,
        name=f"Narrator · {project.id[:6]}",
        description="male, middle-aged, low pitch",
        language=language,
    )
    return upsert_profile(
        settings,
        project.id,
        "narrator",
        voice_id=created["id"],
        voice_name=created["name"],
        language=language,
        description=description,
    )
