"""Draw Things image jobs and manual image import.

`mode: manual-handoff` means no generation happens here: a job records the
target (character / scene / location / prop / other), the editable prompt, the
advanced settings and the entity it belongs to. The UI copies the prompt and
settings sheet into Draw Things, and the resulting file is imported, validated
and attached to the right asset type.

Every path is derived from the project folder; the browser never supplies a
filesystem path.
"""

from __future__ import annotations

import json
import uuid
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, Field

from ..config import Settings
from ..deps import get_settings
from ..models.project import Project
from ..models.story import Scene, StoryCharacter, StoryDocument
from ..database import get_db
from ..services import (
    character_image_service,
    drawthings_service,
    ffmpeg_service,
    image_service,
    job_service,
    lock_service,
    media_service,
    project_store,
    story_service,
)

router = APIRouter(prefix="/projects/{project_id}", tags=["images"])

IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp"}
PROVIDER_ID = "draw-things"
JOB_KIND = "drawthings_image"
NEEDS_IMPORT = "needs_manual_import"

# target -> how an imported image is stored
TARGET_ASSETS = {
    "scene": "scene_image",
    "character": "character_reference",
    "location": "concept_image",
    "prop": "concept_image",
    "other": "concept_image",
}

DRAFT_NEGATIVE = "text, watermark, logo, extra fingers, distorted face, low quality, blurry"


class ImageJobRequest(BaseModel):
    provider: str = Field(default=PROVIDER_ID, max_length=40)
    target: str = Field(default="scene", max_length=20)
    scene_id: str = Field(default="", max_length=80)
    character_id: str = Field(default="", max_length=80)
    prompt: str = Field(min_length=1, max_length=2000)
    negative_prompt: str = Field(default="", max_length=1000)
    model: str = Field(default="", max_length=200)
    width: int = Field(default=1080)
    height: int = Field(default=1920)
    count: int = Field(default=1)
    steps: int = Field(default=8)
    guidance: float = Field(default=1.0)
    seed: int = Field(default=-1)
    sampler: str = Field(default="", max_length=60)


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


def _character(document: StoryDocument, character_id: str) -> StoryCharacter:
    character = next(
        (item for item in document.characters if item.id == character_id), None
    )
    if character is None:
        raise HTTPException(
            status_code=404, detail=f"Character {character_id} is not in the story."
        )
    return character


def _optional_scene(document: StoryDocument, scene_id: str) -> Scene | None:
    if not scene_id:
        return None
    return _scene(document, scene_id)


# --------------------------------------------------------------------------- #
# Prompt building per target
# --------------------------------------------------------------------------- #

# --------------------------------------------------------------------------- #
# Discovery
# --------------------------------------------------------------------------- #

@router.get("/image/providers")
def image_providers(project_id: str, settings: Settings = Depends(get_settings)) -> dict:
    _project(settings, project_id)
    return {
        "providers": [drawthings_service.status()],
        "targets": [
            {"id": key, "name": name} for key, name in drawthings_service.TARGETS.items()
        ],
        "defaults": {
            "width": 1080,
            "height": 1920,
            "count": 1,
            "steps": 8,
            "guidance": 1.0,
            "seed": -1,
            "sampler": "",
        },
        "mock_provider": {
            "id": "mock",
            "name": "Mock placeholder (FFmpeg)",
            "available": bool(ffmpeg_service.binary("ffmpeg")),
            "mode": "automatic",
        },
    }


@router.get("/image/models")
def image_models(project_id: str, settings: Settings = Depends(get_settings)) -> dict:
    _project(settings, project_id)
    provider = drawthings_service.status()
    return {
        "models": provider["models"],
        "selectable": False,
        "note": provider["models_note"],
        "detail": provider["detail"],
    }


class CharacterImageRequest(BaseModel):
    provider: str = Field(default="mock", max_length=40)
    model: str = Field(default="", max_length=200)
    prompt: str = Field(default="", max_length=4000)


class BatchCharacterRequest(BaseModel):
    provider: str = Field(default="mock", max_length=40)
    model: str = Field(default="", max_length=200)
    only_missing: bool = True


@router.post("/characters/images", status_code=status.HTTP_202_ACCEPTED)
def generate_character_images(
    project_id: str,
    payload: BatchCharacterRequest,
    settings: Settings = Depends(get_settings),
) -> dict:
    """Draw every character reference that has no approved sheet yet."""
    project = _project(settings, project_id)
    document = _document(settings, project)
    available = {
        provider["id"]
        for provider in image_service.providers(settings)
        if provider.get("available")
    }
    if payload.provider not in available:
        raise HTTPException(
            status_code=409,
            detail=f"Image provider '{payload.provider}' is not available on this machine.",
        )
    approved = {
        asset.get("character_id")
        for asset in media_service.list_assets(
            settings, project.id, asset_type="character_reference"
        )
        if asset["status"] == "approved" and asset.get("character_id")
    }
    targets: list[str] = []
    skipped: list[dict] = []
    for character in document.characters:
        if lock_service.is_locked(settings, project.id, "character", character.id):
            skipped.append({"character_id": character.id, "reason": "the character is locked"})
            continue
        if payload.only_missing and character.id in approved:
            skipped.append({"character_id": character.id, "reason": "already has a reference"})
            continue
        targets.append(character.id)
    if not targets:
        raise HTTPException(
            status_code=409, detail="Every character already has an approved reference."
        )
    job_id = job_service.create_job(
        settings,
        project.id,
        "character_images",
        f"{len(targets)} character references ({payload.provider})",
    )
    job_service.run_async(
        settings,
        job_id,
        lambda: _run_character_images(settings, project, payload, targets),
    )
    return {
        "job_id": job_id,
        "status": "queued",
        "character_ids": targets,
        "skipped": skipped,
    }


@router.post("/characters/{character_id}/image", status_code=status.HTTP_202_ACCEPTED)
def generate_character_image(
    project_id: str,
    character_id: str,
    payload: CharacterImageRequest,
    settings: Settings = Depends(get_settings),
) -> dict:
    """Draw a character reference sheet with a real image engine."""
    project = _project(settings, project_id)
    document = _document(settings, project)
    character = _character(document, character_id)
    if character is None:
        raise HTTPException(
            status_code=404, detail="Character not found in the current story."
        )
    try:
        lock_service.require_unlocked(settings, project.id, "character", character.id)
    except lock_service.LockedError as exc:
        raise HTTPException(status_code=423, detail=str(exc)) from exc
    available = {
        provider["id"]
        for provider in image_service.providers(settings)
        if provider.get("available")
    }
    if payload.provider not in available:
        raise HTTPException(
            status_code=409,
            detail=f"Image provider '{payload.provider}' is not available on this machine.",
        )
    job_id = job_service.create_job(
        settings,
        project.id,
        "character_image",
        f"Reference for {character.id} ({payload.provider})",
    )
    job_service.run_async(
        settings,
        job_id,
        lambda: character_image_service.run_character_image(
            settings, project, character.id, payload.provider, payload.model, payload.prompt
        ),
    )
    return {"job_id": job_id, "status": "queued"}


def _run_character_images(
    settings: Settings,
    project: Project,
    payload: BatchCharacterRequest,
    character_ids: list[str],
) -> dict:
    """Draw the queued references, keeping earlier sheets when one fails."""
    def one(character_id: str) -> dict:
        result = character_image_service.run_character_image(
            settings, project, character_id, payload.provider, payload.model
        )
        return {
            "asset_id": result["asset_id"],
            "character_id": character_id,
            "url": result["url"],
        }

    succeeded, errors = job_service.run_parallel(
        settings,
        character_ids,
        one,
        workers=settings.batch_workers,
        label="Reference",
    )
    created = [value for _, value in succeeded]
    failed: list[dict] = []
    for character_id, exc in errors:
        if not isinstance(
            exc, (image_service.ProviderUnavailable, media_service.MediaError, OSError)
        ):
            raise exc
        failed.append({"character_id": character_id, "error": str(exc)[:300]})
    if not created:
        detail = "; ".join(
            f"{item['character_id']}: {item['error']}" for item in failed
        )[:800]
        raise image_service.ProviderUnavailable(
            "No character reference could be drawn: " + detail
        )
    return {"count": len(created), "references": created, "failed": failed}


@router.post("/characters/{character_id}/prompt")
def store_character_prompt(
    project_id: str, character_id: str, settings: Settings = Depends(get_settings)
) -> dict:
    """Save the character reference prompt as a real, deletable project asset."""
    project = _project(settings, project_id)
    document = _document(settings, project)
    character = _character(document, character_id)
    if character is None:
        raise HTTPException(status_code=422, detail="Unknown character.")
    try:
        lock_service.require_unlocked(settings, project.id, "character", character.id)
    except lock_service.LockedError as exc:
        raise HTTPException(status_code=423, detail=str(exc)) from exc
    prompt = media_service.build_prompt(document, project, "character", None, character)
    folder = media_service.project_root(settings, project) / "prompts"
    folder.mkdir(parents=True, exist_ok=True)
    name = f"character-{character.id}-{uuid.uuid4().hex[:8]}.md"
    (folder / name).write_text(prompt, encoding="utf-8")
    return media_service.register(
        settings,
        project,
        asset_type="character_prompt",
        file_path=f"prompts/{name}",
        provider="prompt-builder",
        prompt=prompt,
        character_id=character.id,
        status="ready",
    )


@router.get("/image/prompt")
def suggested_prompt(
    project_id: str,
    target: str = Query(default="scene", max_length=20),
    scene_id: str = Query(default="", max_length=80),
    character_id: str = Query(default="", max_length=80),
    settings: Settings = Depends(get_settings),
) -> dict:
    project = _project(settings, project_id)
    document = _document(settings, project)
    if target not in TARGET_ASSETS:
        raise HTTPException(status_code=422, detail=f"Unknown target: {target}")
    scene = _optional_scene(document, scene_id)
    character = _character(document, character_id) if character_id else None
    if target == "character" and character is None:
        raise HTTPException(status_code=422, detail="Pick a character for this image.")
    if target == "scene" and scene is None:
        raise HTTPException(status_code=422, detail="Pick a scene for this image.")
    return {
        "target": target,
        "scene_id": scene.id if scene else "",
        "character_id": character.id if character else "",
        "title": (character.name if character else (scene.title if scene else project.title)),
        "prompt": media_service.build_prompt(document, project, target, scene, character),
        "negative_prompt": DRAFT_NEGATIVE,
        "suggested_size": {"width": 1080, "height": 1920}
        if project.aspect_ratio == "9:16"
        else {"width": 1920, "height": 1080},
    }


# --------------------------------------------------------------------------- #
# Jobs (manual handoff)
# --------------------------------------------------------------------------- #

@router.post("/image/jobs", status_code=status.HTTP_202_ACCEPTED)
def create_image_job(
    project_id: str, payload: ImageJobRequest, settings: Settings = Depends(get_settings)
) -> dict:
    project = _project(settings, project_id)
    document = _document(settings, project)

    if payload.provider != PROVIDER_ID:
        raise HTTPException(
            status_code=422,
            detail="This endpoint prepares Draw Things jobs; use the scene image endpoint "
            "for other providers.",
        )
    if payload.target not in TARGET_ASSETS:
        raise HTTPException(status_code=422, detail=f"Unknown target: {payload.target}")
    provider = drawthings_service.status()
    if not provider["available"]:
        raise HTTPException(status_code=409, detail=provider["detail"])

    scene = _optional_scene(document, payload.scene_id)
    character = _character(document, payload.character_id) if payload.character_id else None
    if payload.target == "character" and character is None:
        raise HTTPException(status_code=422, detail="Pick a character for this image.")
    if payload.target in {"scene", "location", "prop"} and scene is None:
        raise HTTPException(status_code=422, detail="Pick a scene for this image.")

    try:
        drawthings_service.validate_size(payload.width, payload.height)
        drawthings_service.validate_advanced(
            steps=payload.steps,
            guidance=payload.guidance,
            seed=payload.seed,
            count=payload.count,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    sheet = drawthings_service.settings_sheet(
        width=payload.width,
        height=payload.height,
        count=payload.count,
        steps=payload.steps,
        guidance=payload.guidance,
        seed=payload.seed,
        sampler=payload.sampler,
        model=payload.model,
    )
    result = {
        "provider": PROVIDER_ID,
        "mode": provider["mode"],
        "target": payload.target,
        "scene_id": scene.id if scene else "",
        "scene_title": scene.title if scene else "",
        "character_id": character.id if character else "",
        "character_name": character.name if character else "",
        "prompt": payload.prompt.strip(),
        "negative_prompt": payload.negative_prompt.strip(),
        "model": payload.model.strip(),
        "width": payload.width,
        "height": payload.height,
        "count": payload.count,
        "steps": payload.steps,
        "guidance": payload.guidance,
        "seed": payload.seed,
        "sampler": payload.sampler.strip(),
        "settings": sheet,
        "clipboard": drawthings_service.clipboard_text(
            payload.prompt, payload.negative_prompt, sheet
        ),
        "instructions": provider["instructions"],
    }
    label = result["character_name"] or result["scene_title"] or project.title
    job_id = job_service.create_job(
        settings,
        project.id,
        JOB_KIND,
        f"Draw Things {payload.target} prompt for {label}",
    )
    job_service.update_job(
        settings,
        job_id,
        status=NEEDS_IMPORT,
        message="Waiting for you to generate in Draw Things and import the result",
        result=json.dumps(result, ensure_ascii=False),
    )
    return {"job_id": job_id, "status": NEEDS_IMPORT, "job": job_service.get_job(settings, job_id)}


@router.get("/image/jobs/{job_id}")
def get_image_job(
    project_id: str, job_id: str, settings: Settings = Depends(get_settings)
) -> dict:
    project = _project(settings, project_id)
    job = job_service.get_job(settings, job_id)
    if job is None or job.get("project_id") != project.id or job.get("kind") != JOB_KIND:
        raise HTTPException(status_code=404, detail="Image job not found")
    return {
        "job_id": job["id"],
        "status": job["status"],
        "error": job["error"],
        "result": job["result"],
    }


@router.get("/image/jobs")
def list_image_jobs(
    project_id: str, settings: Settings = Depends(get_settings)
) -> dict:
    """Recent Draw Things jobs, newest first (used by the gallery panel)."""
    project = _project(settings, project_id)
    with get_db(settings) as conn:
        rows = conn.execute(
            "SELECT * FROM generation_jobs WHERE project_id = ? AND kind = ? "
            "ORDER BY created_at DESC, rowid DESC LIMIT 25",
            (project.id, JOB_KIND),
        ).fetchall()
    jobs = []
    for row in rows:
        job = dict(row)
        result = json.loads(job["result"]) if job.get("result") else None
        if isinstance(result, dict):
            # Jobs created before targets existed belong to the scene stage.
            result.setdefault("target", "scene")
            result.setdefault("scene_title", "")
            result.setdefault("character_name", "")
        job["result"] = result
        jobs.append(job)
    return {"jobs": jobs}


# --------------------------------------------------------------------------- #
# Manual import
# --------------------------------------------------------------------------- #

@router.post("/image/import")
async def import_image(
    project_id: str,
    request: Request,
    filename: str = Query(..., min_length=1, max_length=160),
    target: str = Query(default="scene", max_length=20),
    scene_id: str = Query(default="", max_length=80),
    character_id: str = Query(default="", max_length=80),
    job_id: str | None = Query(default=None, max_length=80),
    settings: Settings = Depends(get_settings),
) -> dict:
    """Import an image produced in Draw Things (raw body, no multipart)."""
    project = _project(settings, project_id)
    document = _document(settings, project)
    if target not in TARGET_ASSETS:
        raise HTTPException(status_code=422, detail=f"Unknown target: {target}")

    scene = _optional_scene(document, scene_id)
    character = _character(document, character_id) if character_id else None
    if target == "character" and character is None:
        raise HTTPException(status_code=422, detail="Pick a character for this image.")
    if target in {"scene", "location", "prop"} and scene is None:
        raise HTTPException(status_code=422, detail="Pick a scene for this image.")

    suffix = Path(filename).suffix.lower()
    if suffix not in IMAGE_SUFFIXES:
        raise HTTPException(
            status_code=415, detail="Only PNG, JPEG or WebP images are accepted."
        )
    body = await request.body()
    if not body:
        raise HTTPException(status_code=400, detail="Empty upload.")
    if len(body) > settings.max_upload_mb * 1024 * 1024:
        raise HTTPException(
            status_code=413, detail=f"File is larger than {settings.max_upload_mb} MB."
        )

    directory = (
        media_service.scene_dir(settings, project, scene.id)
        if scene is not None
        else media_service.project_root(settings, project) / "concepts"
    )
    directory.mkdir(parents=True, exist_ok=True)
    # The stored name never comes from the browser, so traversal is impossible.
    path = directory / f"drawthings-{uuid.uuid4().hex[:8]}{suffix}"
    path.write_bytes(body)
    try:
        info = ffmpeg_service.probe(path)
    except ffmpeg_service.FFmpegError:
        path.unlink(missing_ok=True)
        raise HTTPException(status_code=415, detail="That file is not a readable image.") from None
    if not info.get("width") or not info.get("height"):
        path.unlink(missing_ok=True)
        raise HTTPException(status_code=415, detail="That file is not a readable image.")

    prompt = ""
    job = job_service.get_job(settings, job_id) if job_id else None
    if job and job.get("project_id") == project.id and job.get("kind") == JOB_KIND:
        prompt = ((job.get("result") or {}).get("prompt")) or ""

    asset = media_service.register(
        settings,
        project,
        asset_type=TARGET_ASSETS[target],
        file_path=media_service.relative_path(settings, project, path),
        provider="draw-things-manual",
        model="",
        prompt=prompt or f"Imported from Draw Things ({target})",
        scene_id=scene.id if scene else None,
        character_id=character.id if character else None,
        width=info.get("width"),
        height=info.get("height"),
        options={
            "imported": True,
            "target": target,
            "source_filename": Path(filename).name,
        },
    )
    if job:
        job_service.update_job(
            settings,
            job["id"],
            status="completed",
            message="Imported",
            result=json.dumps(
                {**(job.get("result") or {}), "asset_id": asset["id"]}, ensure_ascii=False
            ),
        )
    media_service.advance_stage(settings, project, document)
    return {"asset": asset, "job": job_service.get_job(settings, job_id) if job_id else None}
