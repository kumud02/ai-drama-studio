"""Character reference sheets: draw, register and approve one character image.

The job bodies live here so production can draw references without importing
the images router.
"""

from __future__ import annotations

import uuid

from ..config import Settings
from ..models.project import Project
from ..models.story import StoryCharacter, StoryDocument
from . import image_service, media_service, story_service


def _character(document: StoryDocument, character_id: str) -> StoryCharacter:
    character = next(
        (item for item in document.characters if item.id == character_id), None
    )
    if character is None:
        raise media_service.MediaError("That character is no longer in the story.")
    return character


def run_character_image(
    settings: Settings,
    project: Project,
    character_id: str,
    provider: str,
    model: str = "",
    prompt: str | None = "",
) -> dict:
    """Draw one character reference and approve it, ready for review."""
    document = story_service.current_document(settings, project)
    if document is None:
        raise media_service.MediaError("Generate a story before making images.")
    character = _character(document, character_id)
    text = (prompt or "").strip() or media_service.build_prompt(
        document, project, "character", None, character
    )
    width, height = (1080, 1920) if project.aspect_ratio == "9:16" else (1920, 1080)
    directory = media_service.project_root(settings, project) / "characters" / "references"
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{character.id}-{uuid.uuid4().hex[:8]}.png"
    info = image_service.generate(
        settings,
        provider,
        out_path=path,
        width=width,
        height=height,
        seed_text=f"{project.id}:{character.id}:{text}",
        prompt=text,
        model=model,
    )
    asset = media_service.register(
        settings,
        project,
        asset_type="character_reference",
        file_path=media_service.relative_path(settings, project, path),
        provider=provider,
        model=info.get("model", ""),
        prompt=text,
        character_id=character.id,
        width=info.get("width"),
        height=info.get("height"),
        options={
            key: info[key]
            for key in ("seed", "prompt_id", "prompt_file", "engine", "generated_size")
            if key in info
        },
    )
    # A generated reference is usable immediately, like an upload.
    approved = media_service.approve(settings, project.id, asset["id"])
    return {
        "asset_id": approved["id"],
        "url": approved["url"],
        "character_id": character.id,
        "provider": provider,
        "model": approved.get("model") or info.get("model", ""),
        "prompt_file": info.get("prompt_file", ""),
    }
