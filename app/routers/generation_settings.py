"""Project and per-scene generation engine choices."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from ..config import Settings
from ..deps import get_settings
from ..models.project import Project
from ..services import generation_settings, project_store, story_service

router = APIRouter(prefix="/projects/{project_id}", tags=["generation settings"])


class GenerationChoice(BaseModel):
    image_provider: str = Field(default="", max_length=40)
    image_model: str = Field(default="", max_length=200)
    video_provider: str = Field(default="", max_length=40)
    voice_provider: str = Field(default="", max_length=40)


class GenerationSettingsUpdate(BaseModel):
    defaults: GenerationChoice | None = None
    scenes: dict[str, GenerationChoice] = Field(default_factory=dict, max_length=60)


def _project(settings: Settings, project_id: str) -> Project:
    try:
        return project_store.fetch_project(settings, project_id)
    except project_store.ProjectNotFound:
        raise HTTPException(status_code=404, detail="Project not found") from None


@router.get("/generation-settings")
def get_generation_settings(
    project_id: str, settings: Settings = Depends(get_settings)
) -> dict:
    project = _project(settings, project_id)
    return generation_settings.get_all(settings, project.id)


@router.put("/generation-settings")
def save_generation_settings(
    project_id: str,
    payload: GenerationSettingsUpdate,
    settings: Settings = Depends(get_settings),
) -> dict:
    project = _project(settings, project_id)
    if payload.scenes:
        document = story_service.current_document(settings, project)
        known = {scene.id for scene in document.scenes} if document else set()
        unknown = sorted(scene_id for scene_id in payload.scenes if scene_id not in known)
        if unknown:
            raise HTTPException(
                status_code=404, detail="Not in this story: " + ", ".join(unknown)
            )
    return generation_settings.set_all(
        settings,
        project.id,
        defaults=(
            payload.defaults.model_dump(exclude_unset=True)
            if payload.defaults
            else None
        ),
        scenes={
            scene_id: choice.model_dump(exclude_unset=True)
            for scene_id, choice in payload.scenes.items()
        },
    )
