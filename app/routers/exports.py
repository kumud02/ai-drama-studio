"""Render the final MP4 and list exports."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field

from ..config import Settings
from ..deps import get_settings
from ..models.project import Project
from ..services import (
    assembly_service,
    job_service,
    media_service,
    production_service,
    project_store,
    render_service,
    story_service,
)

router = APIRouter(prefix="/projects/{project_id}", tags=["exports"])


class RenderRequest(BaseModel):
    """How scenes meet. `cut` keeps the classic hard joins."""

    transition: str = Field(default="cut", max_length=20)
    transition_sec: float | None = Field(default=None, ge=0.1, le=1.5)
    # Explicit opt-in for an export that leaves known gaps (stale images, missing
    # references, no voice on some scenes). It never bypasses missing clips.
    allow_partial: bool = False


def _project(settings: Settings, project_id: str) -> Project:
    try:
        return project_store.fetch_project(settings, project_id)
    except project_store.ProjectNotFound:
        raise HTTPException(status_code=404, detail="Project not found") from None


@router.post("/render", status_code=status.HTTP_202_ACCEPTED)
def render_project(
    project_id: str,
    payload: RenderRequest | None = None,
    settings: Settings = Depends(get_settings),
) -> dict:
    request = payload or RenderRequest()
    transition = assembly_service.normalise_transition(request.transition)
    project = _project(settings, project_id)
    document = story_service.current_document(settings, project)
    if document is None:
        raise HTTPException(status_code=409, detail="Generate a story first.")

    report = production_service.validate(settings, project, document)
    blocking = [check for check in report["checks"] if check["blocks_render"]]
    if blocking:
        raise HTTPException(
            status_code=409,
            detail="Render blocked: "
            + "; ".join(check["message"] for check in blocking)[:1200],
        )
    gap_count = len(report["warnings"])
    partial = bool(request.allow_partial and gap_count)

    label = "Export · approved clips → MP4"
    if transition != "cut":
        label += f" ({transition})"
    if partial:
        label += f" · partial ({gap_count} open checks)"
    job_id = job_service.create_job(settings, project.id, "render", label)
    job_service.run_async(
        settings,
        job_id,
        lambda: render_service.run_render(
            settings, project, job_id, transition, request.transition_sec, partial
        ),
    )
    return {
        "job_id": job_id,
        "status": "queued",
        "transition": transition,
        "partial": partial,
        "warnings": [check["code"] for check in report["warnings"]],
    }


@router.get("/validate")
def validate_project(
    project_id: str, settings: Settings = Depends(get_settings)
) -> dict:
    """Pre-export checklist: what is missing, stale or fine, and what blocks."""
    project = _project(settings, project_id)
    document = story_service.current_document(settings, project)
    report = production_service.validate(settings, project, document)
    report["project_id"] = project.id
    return report


@router.get("/exports")
def list_exports(project_id: str, settings: Settings = Depends(get_settings)) -> dict:
    project = _project(settings, project_id)
    exports = media_service.list_assets(settings, project.id, asset_type="export")
    return {"exports": exports}
