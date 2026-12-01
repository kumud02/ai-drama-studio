"""Lip-sync jobs and manual import.

The scene's approved clip is lip-synced outside the app (or by a local tool the
user runs), then imported here as a `scene_lipsync` asset. Once approved it
replaces the scene clip in the final render. Nothing is uploaded anywhere.
"""

from __future__ import annotations

import json
import shutil
import uuid
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, Field

from ..config import Settings
from ..deps import get_settings
from ..models.project import Project
from ..models.story import Scene, StoryDocument
from ..services import (
    assembly_service,
    ffmpeg_service,
    job_service,
    lipsync_service,
    lock_service,
    media_service,
    production_service,
    project_store,
    story_service,
)

router = APIRouter(prefix="/projects/{project_id}/lipsync", tags=["lipsync"])

VIDEO_SUFFIXES = {".mp4", ".mov", ".m4v", ".webm"}
JOB_KIND = "lipsync"
NEEDS_IMPORT = "needs_manual_import"


class LipsyncRequest(BaseModel):
    scene_id: str = Field(min_length=1, max_length=80)
    provider: str = Field(default="manual", max_length=40)
    note: str = Field(default="", max_length=300)


def _project(settings: Settings, project_id: str) -> Project:
    try:
        return project_store.fetch_project(settings, project_id)
    except project_store.ProjectNotFound:
        raise HTTPException(status_code=404, detail="Project not found") from None


def _run_auto(
    settings: Settings, project: Project, scene_id: str, provider: dict
) -> dict:
    """Sync one scene in the app: dialogue mix + Wav2Lip + registered asset."""
    document: StoryDocument | None = story_service.current_document(settings, project)
    if document is None:
        raise media_service.MediaError("Generate a story first.")
    scene = next((item for item in document.scenes if item.id == scene_id), None)
    if scene is None:
        raise media_service.MediaError(f"Scene {scene_id} is not in the story.")

    clip = media_service.approved_for_scene(settings, project.id, scene_id, "scene_clip")
    if clip is None:
        raise media_service.MediaError("Approve a clip for this scene first.")
    clip_path = media_service.absolute_path(settings, project, clip["file_path"])
    duration = float(clip["duration_sec"] or 0) or float(
        ffmpeg_service.probe(clip_path).get("duration_sec") or 0
    )
    if duration <= 0:
        raise media_service.MediaError("The clip for this scene has no readable duration.")

    directory = media_service.scene_dir(settings, project, scene.id)
    work = directory / f".lipsync-{uuid.uuid4().hex[:8]}"
    work.mkdir(parents=True, exist_ok=True)
    try:
        audio_path: Path | None = None
        lines = assembly_service.voice_lines_for_scene(settings, project.id, scene.id)
        if lines:
            audio_path = work / "dialogue.wav"
            assembly_service.build_voice_track(
                settings, project, lines, duration, audio_path
            )
        else:
            narration = media_service.approved_for_scene(
                settings, project.id, scene.id, "narration"
            )
            if narration is not None:
                candidate = media_service.absolute_path(
                    settings, project, narration["file_path"]
                )
                audio_path = candidate if candidate.is_file() else None
        if audio_path is None or not audio_path.is_file():
            raise media_service.MediaError(
                "Voice this scene first: automatic lip-sync needs its dialogue audio."
            )

        out_path = directory / f"lipsync-{uuid.uuid4().hex[:8]}.mp4"
        info = lipsync_service.run_wav2lip(clip_path, audio_path, out_path)
        probe = ffmpeg_service.probe(out_path)
        asset = media_service.register(
            settings,
            project,
            asset_type="scene_lipsync",
            file_path=media_service.relative_path(settings, project, out_path),
            provider="wav2lip",
            model=str(info.get("checkpoint", "")),
            prompt=f"Lip-synced with Wav2Lip for {scene.id}",
            scene_id=scene.id,
            width=probe.get("width"),
            height=probe.get("height"),
            duration_sec=round(float(probe.get("duration_sec") or duration), 3),
            options={
                "source_clip": clip["id"],
                "audio": "dialogue" if lines else "narration",
                "mode": provider.get("mode"),
            },
        )
        media_service.advance_stage(settings, project, document)
        return {
            "asset_id": asset["id"],
            "url": asset["url"],
            "scene_id": scene.id,
            "duration_sec": asset["duration_sec"],
            "provider": "wav2lip",
        }
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _scene(settings: Settings, project: Project, scene_id: str) -> Scene:
    document: StoryDocument | None = story_service.current_document(settings, project)
    if document is None:
        raise HTTPException(status_code=409, detail="Generate a story first.")
    scene = next((item for item in document.scenes if item.id == scene_id), None)
    if scene is None:
        raise HTTPException(status_code=404, detail=f"Scene {scene_id} is not in the story.")
    return scene


def _guard(settings: Settings, project: Project, scene_id: str) -> None:
    try:
        lock_service.require_unlocked(
            settings, project.id, "clip", scene_id, "This scene's clip is locked."
        )
    except lock_service.LockedError as exc:
        raise HTTPException(status_code=423, detail=str(exc)) from exc


@router.get("/providers")
def providers(project_id: str, settings: Settings = Depends(get_settings)) -> dict:
    _project(settings, project_id)
    providers_list = lipsync_service.providers()
    auto = [p for p in providers_list if p.get("mode") == "auto-run"]
    return {
        "providers": providers_list,
        "mode": "auto-run" if auto else "manual-handoff",
        "detail": (
            "Lip-sync runs in the app: the scene's dialogue is mixed, Wav2Lip syncs the "
            "approved clip and the result is registered for review."
            if auto
            else "Lip-sync is done outside the app: sync the approved clip and import "
            "the result. Wav2Lip, SadTalker and Rhubarb are only detected if installed."
        ),
    }


@router.post("/jobs", status_code=status.HTTP_202_ACCEPTED)
def create_job(
    project_id: str, payload: LipsyncRequest, settings: Settings = Depends(get_settings)
) -> dict:
    project = _project(settings, project_id)
    scene = _scene(settings, project, payload.scene_id)
    _guard(settings, project, scene.id)

    available = {p["id"]: p for p in lipsync_service.providers() if p["available"]}
    provider = available.get(payload.provider)
    if provider is None:
        raise HTTPException(
            status_code=409,
            detail=(
                f"Lip-sync provider '{payload.provider}' is not available on this Mac. "
                "Use the manual handoff."
            ),
        )
    clip = media_service.approved_for_scene(settings, project.id, scene.id, "scene_clip")
    narration = media_service.approved_for_scene(
        settings, project.id, scene.id, "narration"
    )
    result = {
        "scene_id": scene.id,
        "scene_title": scene.title,
        "provider": provider["id"],
        "mode": provider["mode"],
        "instructions": provider["instructions"],
        "clip_asset_id": clip["id"] if clip else "",
        "narration_asset_id": narration["id"] if narration else "",
        "warnings": [
            warning
            for warning, missing in (
                ("Approve a clip for this scene first.", clip is None),
                ("Approve narration for this scene first.", narration is None),
            )
            if missing
        ],
    }
    if provider["mode"] == "auto-run":
        if result["warnings"]:
            raise HTTPException(
                status_code=409, detail=" ".join(result["warnings"])
            )
        if not assembly_service.voice_lines_for_scene(settings, project.id, scene.id) and not narration:
            raise HTTPException(
                status_code=409,
                detail="Voice this scene first: automatic lip-sync needs its dialogue audio.",
            )
        job_id = job_service.create_job(
            settings, project.id, JOB_KIND, f"Lip sync {scene.id} ({provider['name']})"
        )
        job_service.run_async(
            settings, job_id, lambda: _run_auto(settings, project, scene.id, provider)
        )
        return {
            "job_id": job_id,
            "status": "queued",
            "mode": provider["mode"],
            "provider": provider["id"],
        }

    job_id = job_service.create_job(
        settings, project.id, JOB_KIND, f"Lip sync {scene.id} ({provider['name']})"
    )
    job_service.update_job(
        settings,
        job_id,
        status=NEEDS_IMPORT,
        message="Waiting for the lip-synced clip to be imported",
        result=json.dumps(result, ensure_ascii=False),
    )
    return {
        "job_id": job_id,
        "status": NEEDS_IMPORT,
        "job": job_service.get_job(settings, job_id),
    }


@router.get("/jobs/{job_id}")
def get_job(
    project_id: str, job_id: str, settings: Settings = Depends(get_settings)
) -> dict:
    project = _project(settings, project_id)
    job = job_service.get_job(settings, job_id)
    if job is None or job.get("project_id") != project.id or job.get("kind") != JOB_KIND:
        raise HTTPException(status_code=404, detail="Lip-sync job not found")
    return {"job_id": job["id"], "status": job["status"], "error": job["error"], "result": job["result"]}


class BatchLipsyncRequest(BaseModel):
    provider: str = Field(default="manual", max_length=40)
    scene_ids: list[str] = Field(default_factory=list, max_length=60)
    only_missing: bool = True


def _has_reusable_lipsync(
    settings: Settings, project: Project, scene_id: str
) -> bool:
    """A synced clip that is approved or still waiting for review."""
    for asset in media_service.list_assets(
        settings, project.id, asset_type="scene_lipsync", scene_id=scene_id
    ):
        if asset["status"] in {"approved", "ready"}:
            return True
    return False


@router.post("/batch")
def create_batch_job(
    project_id: str,
    payload: BatchLipsyncRequest,
    settings: Settings = Depends(get_settings),
) -> dict:
    """Lip-sync every scene that needs it and has no synced clip yet.

    With an automatic engine installed, one job walks those scenes. Without one,
    nothing is queued: the scenes come back so the UI can send the user to each
    scene's import box instead of pretending work started.
    """
    project = _project(settings, project_id)
    document: StoryDocument | None = story_service.current_document(settings, project)
    if document is None:
        raise HTTPException(status_code=409, detail="Generate a story first.")

    available = {p["id"]: p for p in lipsync_service.providers() if p["available"]}
    provider = available.get(payload.provider)
    if provider is None:
        raise HTTPException(
            status_code=409,
            detail=(
                f"Lip-sync provider '{payload.provider}' is not available on this Mac. "
                "Use the manual handoff."
            ),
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

    auto = provider["mode"] == "auto-run"
    targets: list[str] = []
    skipped: list[dict] = []
    awaiting_clip = awaiting_audio = 0
    for scene in wanted:
        if not production_service.lip_sync_needed(scene):
            continue  # voice-over only: nothing to sync
        try:
            lock_service.require_unlocked(settings, project.id, "clip", scene.id)
        except lock_service.LockedError:
            skipped.append({"scene_id": scene.id, "reason": "the clip is locked"})
            continue
        if payload.only_missing and _has_reusable_lipsync(settings, project, scene.id):
            skipped.append({"scene_id": scene.id, "reason": "already lip-synced"})
            continue
        clip = media_service.approved_for_scene(
            settings, project.id, scene.id, "scene_clip"
        )
        if clip is None:
            awaiting_clip += 1
            skipped.append({"scene_id": scene.id, "reason": "needs an approved clip"})
            continue
        if auto:
            lines = assembly_service.voice_lines_for_scene(settings, project.id, scene.id)
            narration = media_service.approved_for_scene(
                settings, project.id, scene.id, "narration"
            )
            if not lines and narration is None:
                awaiting_audio += 1
                skipped.append({"scene_id": scene.id, "reason": "needs voice audio"})
                continue
        targets.append(scene.id)
    if not targets:
        if awaiting_clip:
            raise HTTPException(
                status_code=409,
                detail=(
                    "Approve a clip first: "
                    f"{awaiting_clip} scene(s) still have no approved clip."
                ),
            )
        if awaiting_audio:
            raise HTTPException(
                status_code=409,
                detail=(
                    "Voice those scenes first: "
                    f"{awaiting_audio} scene(s) still have no audio."
                ),
            )
        raise HTTPException(
            status_code=409, detail="Every scene that needs lip sync already has a clip."
        )

    if not auto:
        return {
            "mode": "manual-handoff",
            "provider": provider["id"],
            "scene_ids": targets,
            "skipped": skipped,
            "detail": (
                f"No automatic lip-sync engine is installed: sync {len(targets)} "
                "clip(s) outside the app, then import each MP4 in its scene."
            ),
        }

    job_id = job_service.create_job(
        settings,
        project.id,
        JOB_KIND,
        f"Lip sync {len(targets)} scenes ({provider['name']})",
    )
    job_service.run_async(
        settings, job_id, lambda: _run_batch(settings, project, provider, targets)
    )
    return {
        "job_id": job_id,
        "status": "queued",
        "mode": "auto-run",
        "provider": provider["id"],
        "scene_ids": targets,
        "skipped": skipped,
    }


def _run_batch(
    settings: Settings, project: Project, provider: dict, scene_ids: list[str]
) -> dict:
    """Sync the queued scenes, keeping earlier clips when one fails."""

    def one(scene_id: str) -> dict:
        result = _run_auto(settings, project, scene_id, provider)
        return {"asset_id": result["asset_id"], "scene_id": scene_id, "url": result["url"]}

    succeeded, errors = job_service.run_parallel(
        settings,
        scene_ids,
        one,
        workers=settings.batch_workers,
        label="Lip sync",
    )
    created = [value for _, value in succeeded]
    failed: list[dict] = []
    for scene_id, exc in errors:
        if not isinstance(
            exc,
            (
                lipsync_service.LipsyncError,
                media_service.MediaError,
                ffmpeg_service.FFmpegError,
                OSError,
            ),
        ):
            raise exc
        failed.append({"scene_id": scene_id, "error": str(exc)[:300]})
    if not created:
        detail = "; ".join(f"{item['scene_id']}: {item['error']}" for item in failed)[:800]
        raise lipsync_service.LipsyncError("No scene could be lip-synced: " + detail)
    return {"count": len(created), "assets": created, "failed": failed}


@router.post("/import")
async def import_clip(
    project_id: str,
    request: Request,
    scene_id: str = Query(..., min_length=1, max_length=80),
    filename: str = Query(..., min_length=1, max_length=160),
    job_id: str | None = Query(default=None, max_length=80),
    settings: Settings = Depends(get_settings),
) -> dict:
    """Import a lip-synced clip (raw body). Stored as scene_lipsync, never overwritten."""
    project = _project(settings, project_id)
    scene = _scene(settings, project, scene_id)
    _guard(settings, project, scene.id)

    suffix = Path(filename).suffix.lower()
    if suffix not in VIDEO_SUFFIXES:
        raise HTTPException(status_code=415, detail="Only MP4, MOV, M4V or WebM clips are accepted.")
    body = await request.body()
    if not body:
        raise HTTPException(status_code=400, detail="Empty upload.")
    if len(body) > settings.max_upload_mb * 1024 * 1024:
        raise HTTPException(
            status_code=413, detail=f"File is larger than {settings.max_upload_mb} MB."
        )

    directory = media_service.scene_dir(settings, project, scene.id)
    target = directory / f"lipsync-{uuid.uuid4().hex[:8]}{suffix}"
    target.write_bytes(body)
    try:
        info = ffmpeg_service.probe(target)
    except ffmpeg_service.FFmpegError:
        target.unlink(missing_ok=True)
        raise HTTPException(status_code=415, detail="That file is not a readable video.") from None
    duration = float(info.get("duration_sec") or 0)
    if not info.get("width") or not info.get("height") or duration <= 0:
        target.unlink(missing_ok=True)
        raise HTTPException(status_code=415, detail="The clip has no readable video track or duration.")

    asset = media_service.register(
        settings,
        project,
        asset_type="scene_lipsync",
        file_path=media_service.relative_path(settings, project, target),
        provider="lipsync-manual",
        prompt=f"Lip-synced clip for {scene.id}",
        scene_id=scene.id,
        width=info.get("width"),
        height=info.get("height"),
        duration_sec=round(duration, 3),
        options={"source_filename": Path(filename).name},
    )
    job = job_service.get_job(settings, job_id) if job_id else None
    if job and job.get("project_id") == project.id and job.get("kind") == JOB_KIND:
        job_service.update_job(
            settings,
            job["id"],
            status="completed",
            message="Imported",
            result=json.dumps(
                {**(job.get("result") or {}), "asset_id": asset["id"]},
                ensure_ascii=False,
            ),
        )
    document = story_service.current_document(settings, project)
    if document is not None:
        media_service.advance_stage(settings, project, document)
    return {"asset": asset, "job": job_service.get_job(settings, job_id) if job_id else None}
