"""Story endpoints: generate (job), read current version, save edited versions."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Response, status
from pydantic import ValidationError

from ..config import Settings
from ..database import get_db, utcnow
from ..deps import get_settings
from ..models.project import Project
from ..models.story import (
    StoryDocument,
    StoryGenerateRequest,
    StoryResponse,
    StoryRewriteRequest,
    StorySaveRequest,
    StoryVersionSummary,
)
from ..services import (
    ai_log_service,
    cloud_llm_service,
    job_service,
    lock_service,
    media_service,
    production_service,
    project_store,
    story_service,
)

STORY_PROVIDERS = {"ollama", "mock", *cloud_llm_service.PROVIDER_IDS}

router = APIRouter(prefix="/projects/{project_id}/story", tags=["story"])


def _project(settings: Settings, project_id: str) -> Project:
    try:
        return project_store.fetch_project(settings, project_id)
    except project_store.ProjectNotFound:
        raise HTTPException(status_code=404, detail="Project not found") from None


def _summary(row) -> StoryVersionSummary:
    return StoryVersionSummary(
        id=row["id"],
        project_id=row["project_id"],
        version=row["version"],
        provider=row["provider"],
        model=row["model"],
        status=row["status"],
        note=row["note"],
        created_at=row["created_at"],
    )


@router.get("", response_model=StoryResponse)
def get_story(project_id: str, settings: Settings = Depends(get_settings)) -> StoryResponse:
    project = _project(settings, project_id)
    with get_db(settings) as conn:
        row = conn.execute(
            "SELECT * FROM story_versions WHERE project_id = ? ORDER BY version DESC LIMIT 1",
            (project.id,),
        ).fetchone()
    if row is None:
        return StoryResponse()
    return StoryResponse(version=_summary(row), document=StoryDocument.model_validate_json(row["content"]))


@router.get("/draft")
def get_story_draft(project_id: str, settings: Settings = Depends(get_settings)) -> dict:
    """The autosaved editor state, if it differs from the saved version."""
    project = _project(settings, project_id)
    with get_db(settings) as conn:
        row = conn.execute(
            "SELECT content, updated_at FROM story_drafts WHERE project_id = ?",
            (project.id,),
        ).fetchone()
    if row is None:
        return {"document": None, "updated_at": ""}
    return {
        "document": StoryDocument.model_validate_json(row["content"]),
        "updated_at": row["updated_at"],
    }


@router.put("/draft")
def save_story_draft(
    project_id: str,
    payload: StorySaveRequest,
    settings: Settings = Depends(get_settings),
) -> dict:
    """Autosave editor state without creating a story version."""
    project = _project(settings, project_id)
    try:
        document = story_service.normalize(payload.document)
    except ValidationError as exc:  # pragma: no cover - pydantic already validates
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    now = utcnow()
    with get_db(settings) as conn:
        conn.execute(
            "INSERT INTO story_drafts (project_id, content, updated_at) VALUES (?, ?, ?) "
            "ON CONFLICT (project_id) DO UPDATE SET "
            "content = excluded.content, updated_at = excluded.updated_at",
            (project.id, document.model_dump_json(), now),
        )
    return {"document": document, "updated_at": now}


@router.delete("/draft", status_code=status.HTTP_204_NO_CONTENT)
def discard_story_draft(
    project_id: str, settings: Settings = Depends(get_settings)
) -> Response:
    project = _project(settings, project_id)
    with get_db(settings) as conn:
        conn.execute("DELETE FROM story_drafts WHERE project_id = ?", (project.id,))
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/ai-calls")
def list_ai_calls(
    project_id: str, limit: int = 50, settings: Settings = Depends(get_settings)
) -> dict:
    """Recent model calls for this project: prompt, raw answer, duration, error."""
    project = _project(settings, project_id)
    return {"calls": ai_log_service.list_calls(settings, project.id, limit)}


@router.delete("/ai-calls", status_code=status.HTTP_204_NO_CONTENT)
def clear_ai_calls(project_id: str, settings: Settings = Depends(get_settings)) -> Response:
    project = _project(settings, project_id)
    ai_log_service.clear(settings, project.id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/versions", response_model=list[StoryVersionSummary])
def list_versions(
    project_id: str, settings: Settings = Depends(get_settings)
) -> list[StoryVersionSummary]:
    project = _project(settings, project_id)
    with get_db(settings) as conn:
        rows = conn.execute(
            "SELECT * FROM story_versions WHERE project_id = ? ORDER BY version DESC",
            (project.id,),
        ).fetchall()
    return [_summary(row) for row in rows]


@router.post("/rewrite", status_code=status.HTTP_202_ACCEPTED)
def rewrite_story_scenes(
    project_id: str,
    payload: StoryRewriteRequest,
    settings: Settings = Depends(get_settings),
) -> dict:
    """Rewrite chosen scenes in place; locked scenes are never sent to the model."""
    project = _project(settings, project_id)
    try:
        lock_service.script_guard(
            settings, project.id,
            "The script is locked. Unlock it to rewrite scenes.",
        )
    except lock_service.LockedError as exc:
        raise HTTPException(status_code=423, detail=str(exc)) from exc
    provider = payload.provider.strip().lower()
    if provider not in STORY_PROVIDERS:
        raise HTTPException(
            status_code=422,
            detail=f"Unknown story provider: {payload.provider}. Use ollama, openai, gemini or mock.",
        )
    if provider in cloud_llm_service.PROVIDER_IDS:
        key_env = cloud_llm_service.KEY_ENV[provider]
        key = (
            settings.openai_api_key
            if provider == cloud_llm_service.OPENAI_ID
            else settings.gemini_api_key
        )
        if not key:
            raise HTTPException(
                status_code=409,
                detail=f"{provider} needs {key_env} in .env. Add the key and restart the app.",
            )
    document = story_service.current_document(settings, project)
    if document is None:
        raise HTTPException(status_code=409, detail="Generate a story first.")
    known = [scene.id for scene in document.scenes]
    requested = payload.scene_ids or known
    picked = [scene_id for scene_id in requested if scene_id in known]
    if not picked:
        raise HTTPException(
            status_code=422, detail="None of those scenes are in this story."
        )
    label = f"{len(picked)} scene" + ("s" if len(picked) != 1 else "")
    job_id = job_service.create_job(
        settings,
        project.id,
        "story_rewrite",
        f"Story rewrite · {label} ({provider}/{payload.model})",
    )
    job_service.run_async(
        settings, job_id, lambda: _run_rewrite(settings, project, payload, picked)
    )
    return {"job_id": job_id, "status": "queued", "scene_ids": picked}


def _run_rewrite(
    settings: Settings,
    project: Project,
    payload: StoryRewriteRequest,
    scene_ids: list[str],
) -> dict:
    try:
        generated = story_service.rewrite_scenes(
            settings,
            project,
            payload.provider.strip().lower(),
            payload.model,
            payload.temperature,
            scene_ids,
            payload.instruction,
        )
    except story_service.StoryGenerationError as exc:
        if exc.raw:
            story_service.save_raw_response(settings, project, exc.raw)
        raise

    note = "rewrote " + ", ".join(scene_ids)
    if payload.instruction.strip():
        note += f" — {payload.instruction.strip()}"
    saved = story_service.save_version(
        settings, project, generated, status="rewritten", note=note[:500]
    )
    story_service.write_story_files(settings, project, generated.document)
    project_store.touch_project(settings, project.id)
    return {
        "story_version_id": saved["id"],
        "version": saved["version"],
        "scene_ids": scene_ids,
        "model": generated.model,
        "provider": generated.provider,
    }


@router.post("/generate", status_code=status.HTTP_202_ACCEPTED)
def generate_story(
    project_id: str,
    payload: StoryGenerateRequest,
    settings: Settings = Depends(get_settings),
) -> dict:
    project = _project(settings, project_id)
    try:
        lock_service.script_guard(
            settings, project.id,
            "The script is locked. Unlock it to regenerate.",
        )
    except lock_service.LockedError as exc:
        raise HTTPException(status_code=423, detail=str(exc)) from exc
    provider = payload.provider.strip().lower()
    if provider not in STORY_PROVIDERS:
        raise HTTPException(
            status_code=422,
            detail=f"Unknown story provider: {payload.provider}. Use ollama, openai, gemini or mock.",
        )
    if provider in cloud_llm_service.PROVIDER_IDS:
        key_env = cloud_llm_service.KEY_ENV[provider]
        key = (
            settings.openai_api_key
            if provider == cloud_llm_service.OPENAI_ID
            else settings.gemini_api_key
        )
        if not key:
            raise HTTPException(
                status_code=409,
                detail=(
                    f"{provider} story generation needs {key_env} in .env. "
                    "Add the key and restart the app."
                ),
            )
    # Name the run, not the queue: this message stays as the job's title while
    # it executes, so "Queued: …" would contradict the running status.
    job_id = job_service.create_job(
        settings, project.id, "story_generate", f"Story · {provider}/{payload.model}"
    )
    job_service.run_async(settings, job_id, lambda: _run_generation(settings, project, payload))
    return {"job_id": job_id, "status": "queued"}


def _run_generation(settings: Settings, project: Project, payload: StoryGenerateRequest) -> dict:
    existing = story_service.current_document(settings, project)
    try:
        generated = story_service.generate_story(
            settings,
            project,
            payload.model,
            payload.temperature,
            payload.scene_count,
            provider=payload.provider.strip().lower(),
            characters=existing.characters if existing is not None else None,
        )
    except story_service.StoryGenerationError as exc:
        if exc.raw:
            story_service.save_raw_response(settings, project, exc.raw)
        raise

    saved = story_service.save_version(settings, project, generated, status="generated", note=payload.note)
    story_service.write_story_files(settings, project, generated.document)
    if project.stage == "DRAFT":
        project_store.touch_project(settings, project.id, stage="STORY_READY")
    else:
        project_store.touch_project(settings, project.id)

    return {
        "story_version_id": saved["id"],
        "version": saved["version"],
        "model": generated.model,
        "provider": generated.provider,
        "scene_count": len(generated.document.scenes),
        "character_count": len(generated.document.characters),
    }


@router.delete("", status_code=status.HTTP_204_NO_CONTENT)
def delete_story(project_id: str, settings: Settings = Depends(get_settings)) -> Response:
    """Delete the story and everything generated from its scenes.

    The project, its brief and visual style, its music bed and past exports
    stay. Images, clips, takes, drafts, character references and locks go, so
    the next story starts from a clean slate instead of inheriting assets that
    happen to share a scene id.
    """
    project = _project(settings, project_id)
    for asset in media_service.list_assets(settings, project.id):
        if asset["asset_type"] in {"export", "music"}:
            continue
        media_service.delete(settings, project, asset["id"])
    story_service.clear_story_files(settings, project)
    with get_db(settings) as conn:
        for table in (
            "story_versions",
            "story_drafts",
            "dialogue_drafts",
            "chunk_overrides",
            "voice_profiles",
            "asset_locks",
        ):
            conn.execute(f"DELETE FROM {table} WHERE project_id = ?", (project.id,))
    project_store.touch_project(settings, project.id, stage="DRAFT")
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.put("", response_model=StoryResponse)
def save_story(
    project_id: str,
    payload: StorySaveRequest,
    settings: Settings = Depends(get_settings),
) -> StoryResponse:
    """Save the editor contents as a new version; earlier versions are kept."""
    project = _project(settings, project_id)
    try:
        lock_service.script_guard(
            settings, project.id,
            "The script is locked. Unlock it to edit it.",
        )
    except lock_service.LockedError as exc:
        raise HTTPException(status_code=423, detail=str(exc)) from exc
    try:
        document = story_service.normalize(payload.document)
    except ValidationError as exc:  # pragma: no cover - pydantic already validates
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    generated = story_service.GeneratedStory(
        document=document,
        raw=document.model_dump_json(),
        prompt="(edited in Story Studio)",
        provider="user",
        model="manual-edit",
    )
    saved = story_service.save_version(settings, project, generated, status="edited", note=payload.note)
    story_service.write_story_files(settings, project, document)
    # Only the scenes whose text changed lose their image/clip/voice/subtitles.
    production_service.invalidate_script(settings, project, document)
    if project.stage == "DRAFT":
        project_store.touch_project(settings, project.id, stage="STORY_READY")
    else:
        project_store.touch_project(settings, project.id)

    with get_db(settings) as conn:
        row = conn.execute("SELECT * FROM story_versions WHERE id = ?", (saved["id"],)).fetchone()
    return StoryResponse(version=_summary(row), document=document)
