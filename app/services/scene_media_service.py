"""Scene image and clip generation.

The heavy work behind the image and clip endpoints lives here so the routers stay
HTTP glue and the production stages can call the same code without importing
another router. Routers create the job and pass these functions as its body.

Provider choice is injected as a callable, so a batch can follow one engine or
each scene's saved choice without this module knowing about request schemas.
"""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Callable

from ..config import Settings
from ..models.project import Project
from ..models.story import Scene, StoryDocument
from . import (
    ffmpeg_service,
    image_service,
    job_service,
    media_service,
    production_service,
    story_service,
    video_service,
)

# scene id -> (provider, model) / scene id -> provider
ImageChoice = Callable[[str], tuple[str, str]]
VideoChoice = Callable[[str], str]


def _scene(document: StoryDocument, scene_id: str) -> Scene:
    scene = next((item for item in document.scenes if item.id == scene_id), None)
    if scene is None:
        raise media_service.MediaError(
            f"Scene {scene_id} is not in the current story."
        )
    return scene


def scene_references(
    settings: Settings, project: Project, document: StoryDocument, scene: Scene
) -> list[Path]:
    """Approved character sheets for this scene's cast: the identity anchors.

    Every cast member with an approved sheet is returned, in cast order, so a
    multi-character scene is anchored on all of them where the engine supports
    it. Generation degrades gracefully when it does not (see
    `_reference_attempts`).
    """
    approved: dict[str, Path] = {}
    for asset in media_service.list_assets(
        settings, project.id, asset_type="character_reference"
    ):
        character_id = asset.get("character_id") or ""
        if asset["status"] != "approved" or character_id not in (scene.characters or []):
            continue
        if character_id in approved:
            continue  # newest approved sheet wins (list is newest first)
        path = media_service.absolute_path(settings, project, asset["file_path"])
        if path.is_file():
            approved[character_id] = path
    return [approved[cid] for cid in (scene.characters or []) if cid in approved]


def _reference_attempts(references: list[Path]) -> list[list[Path]]:
    """Reference ladders to try, best first.

    Engines differ: a scene is drawn with every cast sheet, then with the lead's
    sheet only when the backend rejects several (Draw Things' MPS backend can
    crash on multi-image references), then with none so the prompt still works.
    """
    attempts: list[list[Path]] = []
    if references:
        attempts.append(list(references))
        if len(references) > 1:
            attempts.append(references[:1])
    attempts.append([])
    return attempts


def generate_scene_image(
    settings: Settings,
    project: Project,
    document: StoryDocument,
    scene: Scene,
    provider: str,
    model: str = "",
    prompt: str = "",
) -> dict:
    """Draw and register one scene image, anchored on the cast's sheets."""
    text = (prompt or "").strip() or media_service.build_image_prompt(
        document, scene, project
    )
    width, height = ffmpeg_service.frame_size(project.aspect_ratio)
    directory = media_service.scene_dir(settings, project, scene.id)
    (directory / "prompt.txt").write_text(text, encoding="utf-8")

    references = scene_references(settings, project, document, scene)
    reference_map = production_service.reference_fingerprint_map(
        settings, project, scene
    )
    out_path = directory / f"image-{uuid.uuid4().hex[:8]}.png"
    info: dict | None = None
    last_error: Exception | None = None
    # A reference can fail inside the engine (its MPS backend is fragile), so the
    # image degrades to the lead's sheet, then to no reference, instead of
    # losing the whole batch.
    for attempt in _reference_attempts(references):
        try:
            info = image_service.generate(
                settings,
                provider,
                out_path=out_path,
                width=width,
                height=height,
                seed_text=f"{project.id}:{scene.id}:{text}",
                prompt=text,
                model=model,
                reference_images=attempt,
            )
            references = attempt
            break
        except image_service.ProviderUnavailable as exc:
            last_error = exc
            continue
    if info is None:
        raise last_error or image_service.ProviderUnavailable("Image generation failed.")
    options = {
        key: info[key]
        for key in (
            "seed",
            "latent_size",
            "prompt_id",
            "prompt_file",
            "engine",
            "generated_size",
            "references",
        )
        if key in info
    }
    if references:
        options["reference_images"] = [path.name for path in references]
    asset = media_service.register(
        settings,
        project,
        asset_type="scene_image",
        file_path=media_service.relative_path(settings, project, out_path),
        provider=provider,
        model=info.get("model", ""),
        prompt=text,
        scene_id=scene.id,
        width=info.get("width"),
        height=info.get("height"),
        options=options,
    )
    # Record what this frame was built from so production can reuse it, and
    # so a reference or style change marks only the assets it really affects.
    inputs = production_service.image_inputs(
        prompt=text,
        style=project.style,
        aspect_ratio=project.aspect_ratio,
        provider=provider,
        model=info.get("model", ""),
        references=[
            reference_map[str(path)] for path in references if str(path) in reference_map
        ],
        prompt_auto=not (prompt or "").strip(),
    )
    return production_service.stamp(settings, project.id, asset, inputs)


def run_scene_image(
    settings: Settings,
    project: Project,
    scene_id: str,
    provider: str,
    model: str = "",
    prompt: str | None = "",
) -> dict:
    """Job body for one scene image."""
    document = story_service.current_document(settings, project)
    if document is None:
        raise media_service.MediaError("Generate a story before making images.")
    scene = _scene(document, scene_id)
    asset = generate_scene_image(
        settings, project, document, scene, provider, model, prompt or ""
    )
    media_service.advance_stage(settings, project, document)
    return {
        "asset_id": asset["id"],
        "url": asset["url"],
        "scene_id": scene_id,
        "provider": provider,
        "model": asset.get("model") or "",
        "prompt_file": (asset.get("settings") or {}).get("prompt_file", ""),
        "file_path": asset["file_path"],
    }


def run_scene_images(
    settings: Settings,
    project: Project,
    scene_ids: list[str],
    choice: ImageChoice,
) -> dict:
    """Job body for a batch of scene images, keeping the ones already drawn."""
    document = story_service.current_document(settings, project)
    if document is None:
        raise media_service.MediaError("Generate a story before making images.")

    def one(scene_id: str) -> dict:
        scene = _scene(document, scene_id)
        provider, model = choice(scene_id)

        def generate() -> dict:
            return generate_scene_image(
                settings, project, document, scene, provider, model
            )

        result = production_service.ensure_scene_image(
            settings,
            project,
            document,
            scene,
            provider=provider,
            model=model,
            prompt="",
            generate=generate,
        )
        asset = result["asset"]
        return {
            "asset_id": asset["id"],
            "scene_id": scene_id,
            "url": asset["url"],
            "action": result["action"],
        }

    succeeded, errors = job_service.run_parallel(
        settings,
        scene_ids,
        one,
        workers=settings.batch_workers,
        label="Image",
    )
    created = [value for _, value in succeeded]
    failed: list[dict] = []
    for scene_id, exc in errors:
        # One stubborn scene must not throw away the images already drawn; the
        # failures come back in the job result for a retry. Anything else (a
        # cancellation, a bug) still fails the whole run.
        if not isinstance(exc, (image_service.ProviderUnavailable, OSError)):
            raise exc
        failed.append({"scene_id": scene_id, "error": str(exc)[:300]})
    media_service.advance_stage(settings, project, document)
    if not created:
        detail = "; ".join(f"{item['scene_id']}: {item['error']}" for item in failed)[:800]
        raise image_service.ProviderUnavailable("No scene image could be drawn: " + detail)
    return {"count": len(created), "assets": created, "failed": failed}


_MOTION_FALLBACK = (
    "subtle natural motion, characters breathe and shift weight, steady camera"
)


def clip_prompt(scene: Scene, image_asset: dict | None) -> str:
    """English motion prompt: the scene action first, then the frame it starts from.

    The action may be written in the story language, which the video model cannot
    read, so only its English part is sent. When the action leaves no English
    behind, the scene's English visual tags describe the movement instead, and a
    neutral motion cue keeps the panel from ever showing an empty prompt.
    """

    def english(*values: str) -> list[str]:
        return [
            text
            for text in (
                media_service.english_only(value or "").strip() for value in values
            )
            if text
        ]

    motion = (
        english(scene.action)
        or english(scene.visual_prompt)
        or english(scene.title, scene.location, scene.time)
        or [_MOTION_FALLBACK]
    )
    direction = ". ".join(english(scene.camera, scene.shot))
    mood = english(scene.emotion)
    frame = ((image_asset or {}).get("prompt") or "").strip()
    parts = [". ".join(motion), direction]
    if mood:
        parts.append(f"expression: {mood[0]}")
    parts.append(frame)
    # The visual tags carry ids like "Character-2", which the video engine
    # would render literally; clean_prompt drops them as the image prompt does.
    prompt = media_service.clean_prompt(". ".join(part for part in parts if part))
    # Never end mid-word or mid-clause: the engine reads a sliced token as noise.
    return media_service.truncate_prompt(prompt)


def run_scene_clip(
    settings: Settings,
    project: Project,
    scene_id: str,
    provider: str,
    prompt: str | None = "",
) -> dict:
    """Job body for one scene clip."""
    document = story_service.current_document(settings, project)
    if document is None:
        raise media_service.MediaError("Generate a story before making clips.")
    scene = _scene(document, scene_id)

    image_asset = media_service.approved_for_scene(
        settings, project.id, scene_id, "scene_image"
    )
    if image_asset is None:
        raise media_service.MediaError("Approve a scene image before generating a clip.")
    image_path = media_service.absolute_path(settings, project, image_asset["file_path"])

    width, height = ffmpeg_service.frame_size(project.aspect_ratio)
    # Long enough for this scene's voice. The engine's native limit still wins,
    # and assembly holds the last frame if the speech outlasts the take.
    duration = production_service.planned_scene_seconds(
        settings, project, document, scene, provider
    )
    directory = media_service.scene_dir(settings, project, scene_id)
    out_path = directory / f"clip-{uuid.uuid4().hex[:8]}.mp4"

    # A prompt typed in the panel wins; otherwise the action plus the English
    # image prompt describes both the movement and this exact frame.
    text = (prompt or "").strip() or clip_prompt(scene, image_asset)

    info = video_service.generate(
        settings,
        provider,
        image_path=image_path,
        out_path=out_path,
        duration_sec=duration,
        width=width,
        height=height,
        prompt=text,
    )
    asset = media_service.register(
        settings,
        project,
        asset_type="scene_clip",
        file_path=media_service.relative_path(settings, project, out_path),
        provider=provider,
        prompt=text,
        scene_id=scene_id,
        width=info.get("width"),
        height=info.get("height"),
        duration_sec=info.get("duration_sec"),
        options={
            "source_image": image_asset["id"],
            "fps": 30,
            "requested_sec": duration,
        },
    )
    inputs = production_service.clip_inputs(
        source_image_id=image_asset["id"],
        source_image_fingerprint=production_service.fingerprint_of(image_asset),
        prompt=text,
        action=media_service.english_only(scene.action or "").strip(),
        provider=provider,
        model="",
        duration_sec=duration,
        prompt_auto=not (prompt or "").strip(),
        camera=media_service.english_only(scene.camera or "").strip(),
        shot=media_service.english_only(scene.shot or "").strip(),
    )
    asset = production_service.stamp(settings, project.id, asset, inputs)
    media_service.advance_stage(settings, project, document)
    return {
        "asset_id": asset["id"],
        "url": asset["url"],
        "scene_id": scene_id,
        "duration_sec": asset["duration_sec"],
        "provider": provider,
    }


def has_current_clip(
    settings: Settings,
    project: Project,
    document: StoryDocument,
    scene: Scene,
    image: dict,
    provider: str,
) -> bool:
    """A clip whose source frame and motion inputs still match this scene."""
    # A lip-synced take is finished work; keep it even though it has no clip
    # fingerprint of its own.
    if any(
        asset["status"] == "approved"
        for asset in media_service.list_assets(
            settings, project.id, asset_type="scene_lipsync", scene_id=scene.id
        )
    ):
        return True
    prompt = clip_prompt(scene, image)
    inputs = production_service.clip_inputs(
        source_image_id=image["id"],
        source_image_fingerprint=production_service.fingerprint_of(image),
        prompt=prompt,
        action=media_service.english_only(scene.action or "").strip(),
        provider=provider,
        model="",
        duration_sec=production_service.planned_scene_seconds(
            settings, project, document, scene, provider
        ),
        prompt_auto=True,
        camera=media_service.english_only(scene.camera or "").strip(),
        shot=media_service.english_only(scene.shot or "").strip(),
    )
    for asset in media_service.list_assets(
        settings, project.id, asset_type="scene_clip", scene_id=scene.id
    ):
        if asset["status"] not in {"approved", "ready"}:
            continue
        if production_service.is_current(asset, inputs):
            return True
        if not production_service.inputs_of(asset) and asset["status"] == "approved":
            production_service.stamp(settings, project.id, asset, inputs)
            return True
    return False


def run_scene_clips(
    settings: Settings,
    project: Project,
    scene_ids: list[str],
    choice: VideoChoice,
) -> dict:
    """Job body for a batch of clips, keeping earlier clips when one fails."""
    document = story_service.current_document(settings, project)
    if document is None:
        raise media_service.MediaError("Generate a story before making clips.")

    def one(scene_id: str) -> dict:
        scene = _scene(document, scene_id)
        provider = choice(scene_id)
        image = media_service.approved_for_scene(
            settings, project.id, scene_id, "scene_image"
        )
        if image is None:
            raise media_service.MediaError(
                "Approve a scene image before generating a clip."
            )
        prompt = clip_prompt(scene, image)

        def generate() -> dict:
            made = run_scene_clip(settings, project, scene_id, provider)
            asset = media_service.get_asset(settings, project.id, made["asset_id"])
            if asset is None:
                raise media_service.MediaError("The generated clip was not registered.")
            return asset

        result = production_service.ensure_clip(
            settings,
            project,
            scene,
            source_image=image,
            prompt=prompt,
            action=media_service.english_only(scene.action or "").strip(),
            provider=provider,
            model="",
            duration_sec=production_service.planned_scene_seconds(
                settings, project, document, scene, provider
            ),
            prompt_auto=True,
            camera=media_service.english_only(scene.camera or "").strip(),
            shot=media_service.english_only(scene.shot or "").strip(),
            generate=generate,
        )
        asset = result["asset"]
        return {
            "asset_id": asset["id"],
            "scene_id": scene_id,
            "url": asset["url"],
            "action": result["action"],
        }

    succeeded, errors = job_service.run_parallel(
        settings,
        scene_ids,
        one,
        workers=settings.batch_workers,
        label="Clip",
    )
    created = [value for _, value in succeeded]
    failed: list[dict] = []
    for scene_id, exc in errors:
        # One stubborn scene must not throw away the clips already made; the
        # failures come back in the job result for a retry.
        if not isinstance(
            exc, (image_service.ProviderUnavailable, media_service.MediaError, OSError)
        ):
            raise exc
        failed.append({"scene_id": scene_id, "error": str(exc)[:300]})
    if not created:
        detail = "; ".join(f"{item['scene_id']}: {item['error']}" for item in failed)[:800]
        raise image_service.ProviderUnavailable("No scene clip could be generated: " + detail)
    return {"count": len(created), "assets": created, "failed": failed}
