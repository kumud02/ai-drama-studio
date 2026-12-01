"""Scene images, mock clips and character reference images.

Long generation always returns a job id; approvals happen immediately.
Uploads use the raw request body (no multipart dependency) with a filename
query parameter, and every file is validated before it is stored.
"""

from __future__ import annotations

import uuid
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from ..config import Settings
from ..deps import get_settings
from ..models.project import Project
from ..models.story import Scene, StoryDocument
from ..services import (
    ffmpeg_service,
    image_service,
    job_service,
    lock_service,
    media_service,
    model_selection,
    production_service,
    project_store,
    scene_media_service,
    storage,
    story_service,
    video_service,
)

assets_router = APIRouter(prefix="/projects/{project_id}", tags=["media"])
files_router = APIRouter(prefix="/media", tags=["media"])

IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp"}


class ImageRequest(BaseModel):
    provider: str = Field(default="", max_length=40)
    model: str = Field(default="", max_length=200)
    prompt: str | None = Field(default=None, max_length=4000)


class VideoRequest(BaseModel):
    provider: str = Field(default="", max_length=40)
    prompt: str | None = Field(default=None, max_length=2000)


def _project(settings: Settings, project_id: str) -> Project:
    try:
        return project_store.fetch_project(settings, project_id)
    except project_store.ProjectNotFound:
        raise HTTPException(status_code=404, detail="Project not found") from None


def _document(settings: Settings, project: Project) -> StoryDocument:
    document = story_service.current_document(settings, project)
    if document is None:
        raise HTTPException(
            status_code=409, detail="Generate a story before working on scenes."
        )
    return document


def _scene(document: StoryDocument, scene_id: str) -> Scene:
    scene = next((item for item in document.scenes if item.id == scene_id), None)
    if scene is None:
        raise HTTPException(status_code=404, detail=f"Scene {scene_id} is not in the current story.")
    return scene


def _available_image_providers(settings: Settings) -> set[str]:
    return {p["id"] for p in image_service.providers(settings) if p["available"]}


def _available_video_providers(settings: Settings) -> set[str]:
    return {p["id"] for p in video_service.providers(settings) if p["available"]}


_ASSET_LOCK_KIND = {
    "scene_image": "image",
    "scene_clip": "clip",
    "scene_lipsync": "clip",
    "narration": "narration",
    "character_prompt": "character",
}


def _guard_scene(settings: Settings, project_id: str, scene_id: str, kind: str) -> None:
    if not kind:
        return
    try:
        lock_service.require_unlocked(settings, project_id, kind, scene_id)
    except lock_service.LockedError as exc:
        raise HTTPException(status_code=423, detail=str(exc)) from exc


def _guard_asset(settings: Settings, project: Project, asset: dict) -> None:
    if asset.get("scene_id"):
        _guard_scene(
            settings,
            project.id,
            asset["scene_id"],
            _ASSET_LOCK_KIND.get(asset["asset_type"], ""),
        )
    if asset.get("character_id"):
        try:
            lock_service.require_unlocked(
                settings, project.id, "character", asset["character_id"]
            )
        except lock_service.LockedError as exc:
            raise HTTPException(status_code=423, detail=str(exc)) from exc


# --------------------------------------------------------------------------- #
# Listing and approvals
# --------------------------------------------------------------------------- #

@assets_router.get("/media")
def list_media(
    project_id: str,
    scene_id: str | None = None,
    asset_type: str | None = None,
    settings: Settings = Depends(get_settings),
) -> dict:
    project = _project(settings, project_id)
    return {
        "assets": media_service.list_assets(settings, project.id, asset_type, scene_id),
        "image_providers": image_service.providers(settings),
        "video_providers": video_service.providers(settings),
    }


@assets_router.post("/media/{asset_id}/approve")
def approve_asset(
    project_id: str, asset_id: str, settings: Settings = Depends(get_settings)
) -> dict:
    project = _project(settings, project_id)
    existing = media_service.get_asset(settings, project.id, asset_id)
    if existing is not None:
        _guard_asset(settings, project, existing)
    try:
        asset = media_service.approve(settings, project.id, asset_id)
    except media_service.MediaError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    document = story_service.current_document(settings, project)
    if document is not None:
        if asset["asset_type"] == "character_reference" and asset.get("character_id"):
            versions = [
                int((other.get("settings") or {}).get("version") or 0)
                for other in media_service.list_assets(
                    settings, project.id, asset_type="character_reference"
                )
                if other.get("character_id") == asset["character_id"]
            ]
            asset = media_service.update_options(
                settings,
                project.id,
                asset["id"],
                {"version": max(versions, default=0) + 1, "approved_at": asset["updated_at"]},
            )
            # A new approved sheet only stales the scenes that character is in.
            production_service.invalidate_character(
                settings, project, document, asset["character_id"]
            )
        asset["stage"] = media_service.advance_stage(settings, project, document)
    return asset


@assets_router.post("/media/{asset_id}/reject")
def reject_asset(
    project_id: str, asset_id: str, settings: Settings = Depends(get_settings)
) -> dict:
    project = _project(settings, project_id)
    try:
        return media_service.set_status(settings, project.id, asset_id, "rejected")
    except media_service.MediaError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@assets_router.delete("/media")
def delete_assets(
    project_id: str,
    asset_type: str | None = None,
    scene_id: str | None = None,
    settings: Settings = Depends(get_settings),
) -> dict:
    """Bulk-delete generated assets. Locked assets are skipped, exports are kept."""
    project = _project(settings, project_id)
    assets = media_service.list_assets(settings, project.id, asset_type, scene_id)
    deleted: list[str] = []
    skipped: list[dict] = []
    for asset in assets:
        if asset["asset_type"] == "export" and asset_type != "export":
            continue
        try:
            if asset.get("scene_id"):
                _guard_scene(
                    settings,
                    project.id,
                    asset["scene_id"],
                    _ASSET_LOCK_KIND.get(asset["asset_type"], ""),
                )
            if asset.get("character_id"):
                lock_service.require_unlocked(
                    settings, project.id, "character", asset["character_id"]
                )
            if asset["asset_type"] == "music":
                lock_service.require_unlocked(settings, project.id, "soundtrack")
            if asset["asset_type"] == "character_reference":
                lock_service.require_unlocked(
                    settings, project.id, "character", asset.get("character_id") or ""
                )
        except lock_service.LockedError:
            skipped.append({"id": asset["id"], "asset_type": asset["asset_type"]})
            continue
        except HTTPException as exc:
            if exc.status_code != 423:
                raise
            skipped.append({"id": asset["id"], "asset_type": asset["asset_type"]})
            continue
        media_service.delete(settings, project, asset["id"])
        deleted.append(asset["id"])
    return {"deleted": len(deleted), "skipped_locked": skipped}


@assets_router.delete("/media/{asset_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_asset(
    project_id: str, asset_id: str, settings: Settings = Depends(get_settings)
) -> Response:
    project = _project(settings, project_id)
    existing = media_service.get_asset(settings, project.id, asset_id)
    if existing is not None:
        _guard_asset(settings, project, existing)
    try:
        media_service.delete(settings, project, asset_id)
    except media_service.MediaError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# --------------------------------------------------------------------------- #
# Scene image / clip generation
# --------------------------------------------------------------------------- #

@assets_router.post("/scenes/{scene_id}/image", status_code=status.HTTP_202_ACCEPTED)
def generate_scene_image(
    project_id: str,
    scene_id: str,
    payload: ImageRequest,
    settings: Settings = Depends(get_settings),
) -> dict:
    project = _project(settings, project_id)
    document = _document(settings, project)
    _scene(document, scene_id)
    _guard_scene(settings, project.id, scene_id, "image")
    available = _available_image_providers(settings)
    provider, model = payload.provider, payload.model
    if not provider:
        picked = model_selection.resolve(
            settings, project.id, scene_id, "scene_image", available=available
        )
        provider, model = picked["provider"], payload.model or picked["model"]
    if not provider:
        raise HTTPException(
            status_code=409,
            detail="No compatible image model is available for this scene.",
        )
    if provider not in available:
        raise HTTPException(
            status_code=409,
            detail=f"Image provider '{provider}' is not available on this machine.",
        )
    job_id = job_service.create_job(
        settings, project.id, "scene_image", f"Image for {scene_id} ({provider})"
    )
    job_service.run_async(
        settings,
        job_id,
        lambda: scene_media_service.run_scene_image(
            settings, project, scene_id, provider, model, payload.prompt
        ),
    )
    return {"job_id": job_id, "status": "queued"}


class RefineRequest(BaseModel):
    """img2img pass over the approved frame: same composition, better surface."""

    provider: str = Field(default="draw-things", max_length=40)
    model: str = Field(default="", max_length=200)
    prompt: str | None = Field(default=None, max_length=4000)
    strength: float = Field(default=0.4, ge=0.05, le=0.85)


@assets_router.post(
    "/scenes/{scene_id}/image/refine", status_code=status.HTTP_202_ACCEPTED
)
def refine_scene_image(
    project_id: str,
    scene_id: str,
    payload: RefineRequest,
    settings: Settings = Depends(get_settings),
) -> dict:
    """Refine the approved image (lighting, skin, materials) without redrawing it."""
    project = _project(settings, project_id)
    document = _document(settings, project)
    _scene(document, scene_id)
    _guard_scene(settings, project.id, scene_id, "image")
    source = media_service.approved_for_scene(
        settings, project.id, scene_id, "scene_image"
    )
    if source is None:
        raise HTTPException(
            status_code=409, detail="Approve a scene image before refining it."
        )
    if payload.provider not in _available_image_providers(settings):
        raise HTTPException(
            status_code=409,
            detail=f"Image provider '{payload.provider}' is not available on this machine.",
        )
    job_id = job_service.create_job(
        settings,
        project.id,
        "scene_image",
        f"Refine {scene_id} ({payload.provider} @ {payload.strength:.2f})",
    )
    job_service.run_async(
        settings,
        job_id,
        lambda: _run_refine(settings, project, scene_id, source["id"], payload),
    )
    return {
        "job_id": job_id,
        "status": "queued",
        "source_asset_id": source["id"],
        "strength": payload.strength,
    }


def _run_refine(
    settings: Settings,
    project: Project,
    scene_id: str,
    source_id: str,
    payload: RefineRequest,
) -> dict:
    document = story_service.current_document(settings, project)
    if document is None:
        raise media_service.MediaError("Generate a story before refining images.")
    scene = _scene(document, scene_id)
    source = media_service.get_asset(settings, project.id, source_id)
    if source is None:
        raise media_service.MediaError("The image to refine no longer exists.")
    source_path = media_service.absolute_path(settings, project, source["file_path"])

    width, height = ffmpeg_service.frame_size(project.aspect_ratio)
    directory = media_service.scene_dir(settings, project, scene_id)
    out_path = directory / f"image-refine-{uuid.uuid4().hex[:8]}.png"
    prompt = (payload.prompt or "").strip() or media_service.build_image_prompt(
        document, scene, project
    )
    info = image_service.refine(
        settings,
        payload.provider,
        source_image=source_path,
        out_path=out_path,
        prompt=prompt,
        model=payload.model,
        strength=payload.strength,
        width=width,
        height=height,
        seed_text=f"{project.id}:{scene.id}:refine",
    )
    options = {
        key: info[key]
        for key in (
            "seed",
            "latent_size",
            "prompt_id",
            "prompt_file",
            "engine",
            "generated_size",
        )
        if key in info
    }
    options.update(
        {
            "refined_from": source_id,
            "strength": payload.strength,
        }
    )
    asset = media_service.register(
        settings,
        project,
        asset_type="scene_image",
        file_path=media_service.relative_path(settings, project, out_path),
        provider=payload.provider,
        model=info.get("model", payload.model),
        prompt=prompt,
        scene_id=scene.id,
        width=info.get("width"),
        height=info.get("height"),
        options=options,
    )
    media_service.advance_stage(settings, project, document)
    return {
        "asset_id": asset["id"],
        "url": asset["url"],
        "scene_id": scene.id,
        "provider": payload.provider,
        "strength": payload.strength,
        "refined_from": source_id,
        "file_path": asset["file_path"],
    }


class BatchImageChoice(BaseModel):
    provider: str = Field(default="", max_length=40)
    model: str = Field(default="", max_length=200)


class BatchImageRequest(BaseModel):
    provider: str = Field(default="", max_length=40)
    model: str = Field(default="", max_length=200)
    scene_ids: list[str] = Field(default_factory=list, max_length=60)
    choices: dict[str, BatchImageChoice] = Field(default_factory=dict, max_length=60)
    only_missing: bool = True




def _image_choice(
    payload: BatchImageRequest,
    settings: Settings,
    project: Project,
    scene_id: str,
    available: set[str],
) -> tuple[str, str, str]:
    choice = payload.choices.get(scene_id)
    provider = (choice.provider if choice else "") or payload.provider
    if provider:
        return provider, (choice.model if choice else "") or payload.model, "explicit"
    picked = model_selection.resolve(
        settings, project.id, scene_id, "scene_image", available=available
    )
    return picked["provider"], picked["model"], picked["source"]


def _has_ready_asset(
    settings: Settings, project_id: str, asset_type: str, scene_id: str
) -> bool:
    return any(
        asset["status"] in {"approved", "ready"}
        for asset in media_service.list_assets(
            settings, project_id, asset_type=asset_type, scene_id=scene_id
        )
    )


@assets_router.post("/images", status_code=status.HTTP_202_ACCEPTED)
def generate_scene_images(
    project_id: str,
    payload: BatchImageRequest,
    settings: Settings = Depends(get_settings),
) -> dict:
    """Draw several scene images in one job (the whole story by default).

    The engine runs one image at a time; batching keeps the heavy slot and the
    job bar busy instead of making the browser start a job per scene.
    """
    project = _project(settings, project_id)
    document = _document(settings, project)
    available = _available_image_providers(settings)
    if payload.provider and payload.provider not in available:
        raise HTTPException(
            status_code=409,
            detail=f"Image provider '{payload.provider}' is not available on this machine.",
        )
    for scene_id, choice in payload.choices.items():
        if choice.provider and choice.provider not in available:
            raise HTTPException(
                status_code=409,
                detail=f"Image provider '{choice.provider}' for {scene_id} is not available.",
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

    resolved: dict[str, tuple[str, str, str]] = {}
    targets: list[str] = []
    for scene in wanted:
        provider, model, source = _image_choice(
            payload, settings, project, scene.id, available
        )
        resolved[scene.id] = (provider, model, source)
        if not provider:
            continue
        if lock_service.is_locked(settings, project.id, "image", scene.id):
            continue
        if payload.only_missing and production_service.current_scene_image(
            settings,
            project,
            document,
            scene,
            provider=provider,
            model=model,
        ):
            # A batch only draws what is missing or stale: an approved image whose
            # inputs are unchanged is reused, so "Generate all" is safe to repeat.
            continue
        # A recommendation must never invalidate work already on disk. Without
        # an explicit engine, an approved image is kept even if the new default
        # engine differs from the one that drew it.
        if (
            payload.only_missing
            and source == "recommended"
            and _has_ready_asset(settings, project.id, "scene_image", scene.id)
        ):
            continue
        targets.append(scene.id)
    if not targets:
        raise HTTPException(
            status_code=409, detail="Every selected scene already has an approved image."
        )

    mixed = any(choice.provider or choice.model for choice in payload.choices.values())
    job_id = job_service.create_job(
        settings,
        project.id,
        "scene_images",
        f"{len(targets)} scene images "
        f"({'per-scene engines' if mixed else payload.provider or 'recommended models'})",
    )
    job_service.run_async(
        settings,
        job_id,
        lambda: scene_media_service.run_scene_images(
            settings,
            project,
            targets,
            lambda scene_id: resolved[scene_id][:2],
        ),
    )
    return {"job_id": job_id, "status": "queued", "scene_ids": targets}


@assets_router.get("/scenes/{scene_id}/clip-prompt")
def scene_clip_prompt(
    project_id: str,
    scene_id: str,
    provider: str = Query(default="", max_length=40),
    settings: Settings = Depends(get_settings),
) -> dict:
    """The motion prompt a clip would receive, so the panel can show and edit it."""
    project = _project(settings, project_id)
    document = _document(settings, project)
    scene = _scene(document, scene_id)
    image_asset = media_service.approved_for_scene(
        settings, project.id, scene_id, "scene_image"
    )
    duration = production_service.planned_scene_seconds(
        settings, project, document, scene, provider
    )
    return {
        "prompt": scene_media_service.clip_prompt(scene, image_asset),
        "duration_sec": duration,
        "has_image": image_asset is not None,
    }


@assets_router.post("/scenes/{scene_id}/video", status_code=status.HTTP_202_ACCEPTED)
def generate_scene_clip(
    project_id: str,
    scene_id: str,
    payload: VideoRequest,
    settings: Settings = Depends(get_settings),
) -> dict:
    project = _project(settings, project_id)
    document = _document(settings, project)
    _scene(document, scene_id)
    _guard_scene(settings, project.id, scene_id, "clip")
    available = _available_video_providers(settings)
    provider = payload.provider
    if not provider:
        provider = model_selection.resolve(
            settings, project.id, scene_id, "video_clip", available=available
        )["provider"]
    if not provider:
        raise HTTPException(
            status_code=409,
            detail="No compatible video model is available for this scene.",
        )
    if provider not in available:
        raise HTTPException(
            status_code=409,
            detail=f"Video provider '{provider}' is not available on this machine.",
        )
    if media_service.approved_for_scene(settings, project.id, scene_id, "scene_image") is None:
        raise HTTPException(
            status_code=409, detail="Approve a scene image before generating a clip."
        )
    job_id = job_service.create_job(
        settings, project.id, "scene_clip", f"Clip for {scene_id} ({provider})"
    )
    job_service.run_async(
        settings,
        job_id,
        lambda: scene_media_service.run_scene_clip(
            settings, project, scene_id, provider, payload.prompt
        ),
    )
    return {"job_id": job_id, "status": "queued"}


class BatchVideoChoice(BaseModel):
    provider: str = Field(default="", max_length=40)


class BatchVideoRequest(BaseModel):
    provider: str = Field(default="", max_length=40)
    scene_ids: list[str] = Field(default_factory=list, max_length=60)
    choices: dict[str, BatchVideoChoice] = Field(default_factory=dict, max_length=60)
    only_missing: bool = True


def _video_choice(
    payload: BatchVideoRequest,
    settings: Settings,
    project: Project,
    scene_id: str,
    available: set[str],
) -> tuple[str, str]:
    choice = payload.choices.get(scene_id)
    provider = (choice.provider if choice and choice.provider else payload.provider)
    if provider:
        return provider, "explicit"
    picked = model_selection.resolve(
        settings, project.id, scene_id, "video_clip", available=available
    )
    return picked["provider"], picked["source"]


@assets_router.post("/videos", status_code=status.HTTP_202_ACCEPTED)
def generate_scene_clips(
    project_id: str,
    payload: BatchVideoRequest,
    settings: Settings = Depends(get_settings),
) -> dict:
    """Animate every scene that has an approved image and no clip yet.

    One job walks the scenes in order, so the batch is safe to repeat: a scene
    that already has an approved (or review-ish) clip is skipped, and so is a
    scene whose still is not approved yet — its clip could not be made anyway.
    """
    project = _project(settings, project_id)
    document = _document(settings, project)
    available = _available_video_providers(settings)
    if payload.provider and payload.provider not in available:
        raise HTTPException(
            status_code=409,
            detail=f"Video provider '{payload.provider}' is not available on this machine.",
        )
    for scene_id, choice in payload.choices.items():
        if choice.provider and choice.provider not in available:
            raise HTTPException(
                status_code=409,
                detail=f"Video provider '{choice.provider}' for {scene_id} is not available.",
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

    resolved: dict[str, tuple[str, str]] = {}
    targets: list[str] = []
    skipped: list[dict] = []
    awaiting_image = 0
    for scene in wanted:
        if lock_service.is_locked(settings, project.id, "clip", scene.id):
            skipped.append({"scene_id": scene.id, "reason": "the clip is locked"})
            continue
        image = media_service.approved_for_scene(
            settings, project.id, scene.id, "scene_image"
        )
        if image is None:
            awaiting_image += 1
            skipped.append({"scene_id": scene.id, "reason": "needs an approved image"})
            continue
        provider, source = _video_choice(payload, settings, project, scene.id, available)
        resolved[scene.id] = (provider, source)
        if not provider:
            skipped.append({"scene_id": scene.id, "reason": "no compatible video model"})
            continue
        if payload.only_missing and scene_media_service.has_current_clip(
            settings, project, document, scene, image, provider
        ):
            skipped.append({"scene_id": scene.id, "reason": "already has a current clip"})
            continue
        if (
            payload.only_missing
            and source == "recommended"
            and _has_ready_asset(settings, project.id, "scene_clip", scene.id)
        ):
            skipped.append({"scene_id": scene.id, "reason": "already has an approved clip"})
            continue
        targets.append(scene.id)
    if not targets:
        if awaiting_image:
            raise HTTPException(
                status_code=409,
                detail=(
                    "Approve a scene image first: "
                    f"{awaiting_image} scene(s) still have no approved image."
                ),
            )
        raise HTTPException(
            status_code=409, detail="Every selected scene already has a current clip."
        )

    mixed = any(choice.provider for choice in payload.choices.values())
    job_id = job_service.create_job(
        settings,
        project.id,
        "scene_clips",
        f"{len(targets)} scene clips "
        f"({'per-scene engines' if mixed else payload.provider or 'recommended models'})",
    )
    job_service.run_async(
        settings,
        job_id,
        lambda: scene_media_service.run_scene_clips(
            settings,
            project,
            targets,
            lambda sid: resolved[sid][0],
        ),
    )
    return {
        "job_id": job_id,
        "status": "queued",
        "scene_ids": targets,
        "skipped": skipped,
    }


# --------------------------------------------------------------------------- #
# Character reference images
# --------------------------------------------------------------------------- #

@assets_router.post("/characters/{character_id}/reference")
async def upload_character_reference(
    project_id: str,
    character_id: str,
    request: Request,
    filename: str = Query(..., min_length=1, max_length=160),
    settings: Settings = Depends(get_settings),
) -> dict:
    """Upload a reference image as the raw request body (no multipart needed)."""
    project = _project(settings, project_id)
    document = _document(settings, project)
    if character_id not in {character.id for character in document.characters}:
        raise HTTPException(
            status_code=404, detail="Character not found in the current story."
        )
    try:
        lock_service.require_unlocked(settings, project.id, "character", character_id)
    except lock_service.LockedError as exc:
        raise HTTPException(status_code=423, detail=str(exc)) from exc

    suffix = Path(filename).suffix.lower()
    if suffix not in IMAGE_SUFFIXES:
        raise HTTPException(
            status_code=415, detail="Only PNG, JPEG or WebP images are accepted."
        )

    body = await request.body()
    if not body:
        raise HTTPException(status_code=400, detail="Empty upload.")
    limit = settings.max_upload_mb * 1024 * 1024
    if len(body) > limit:
        raise HTTPException(
            status_code=413, detail=f"File is larger than {settings.max_upload_mb} MB."
        )

    directory = media_service.project_root(settings, project) / "characters" / "references"
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{storage.slugify(character_id, 'character')}-{uuid.uuid4().hex[:8]}{suffix}"
    path.write_bytes(body)

    try:
        info = ffmpeg_service.probe(path)
    except ffmpeg_service.FFmpegError:
        path.unlink(missing_ok=True)
        raise HTTPException(status_code=415, detail="That file could not be read as an image.") from None
    # ffprobe happily reports a broken file with 0x0 dimensions, so check them.
    if not info.get("width") or not info.get("height"):
        path.unlink(missing_ok=True)
        raise HTTPException(status_code=415, detail="That file could not be read as an image.")

    asset = media_service.register(
        settings,
        project,
        asset_type="character_reference",
        file_path=media_service.relative_path(settings, project, path),
        provider="upload",
        model="user-upload",
        prompt=f"Reference image for {character_id}",
        character_id=character_id,
        width=info.get("width"),
        height=info.get("height"),
    )
    return media_service.approve(settings, project.id, asset["id"])


# --------------------------------------------------------------------------- #
# File serving
# --------------------------------------------------------------------------- #

@files_router.get("/{project_id}/{file_path:path}")
def serve_media_file(
    project_id: str, file_path: str, settings: Settings = Depends(get_settings)
) -> FileResponse:
    project = _project(settings, project_id)
    try:
        path = media_service.absolute_path(settings, project, file_path)
    except media_service.MediaError:
        raise HTTPException(status_code=404, detail="Not found") from None
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Not found")
    return FileResponse(path)
