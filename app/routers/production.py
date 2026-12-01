"""Resumable full production: lock-safe orchestration of the whole pipeline.

One run walks the stages in dependency order and reuses anything current:

    references → images → clips → voice → subtitles → music → validate → export

Each stage is ensure-style (Phase 1 fingerprints), so starting production again
only does the missing or stale work. The run is persisted with a cursor and a
readable log, so a failed or paused run resumes from where it stopped.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field

from ..config import Settings
from ..database import utcnow
from ..deps import get_settings
from ..models.project import Project
from ..services import (
    job_service,
    media_service,
    production_service,
    project_store,
    story_service,
)
from ..services.production_stages import STAGES, StageOptions, run_production

router = APIRouter(prefix="/projects/{project_id}", tags=["production"])

RESUMABLE = ("paused", "failed", "cancelled", "running")


class ProductionRequest(BaseModel):
    """How the run should behave. Safe defaults: reuse everything current."""

    resume: bool = False
    auto_approve: bool = True
    stages: list[str] = Field(default_factory=list, max_length=len(STAGES))
    image_provider: str = Field(default="", max_length=40)
    image_model: str = Field(default="", max_length=200)
    video_provider: str = Field(default="", max_length=40)
    voice_provider: str = Field(default="", max_length=40)
    transition: str = Field(default="cut", max_length=20)
    transition_sec: float | None = Field(default=None, ge=0.1, le=1.5)
    allow_partial_export: bool = False


def _project(settings: Settings, project_id: str) -> Project:
    try:
        return project_store.fetch_project(settings, project_id)
    except project_store.ProjectNotFound:
        raise HTTPException(status_code=404, detail="Project not found") from None


def _document(settings: Settings, project: Project):
    document = story_service.current_document(settings, project)
    if document is None or not document.scenes:
        raise HTTPException(
            status_code=409, detail="Generate a story with at least one scene first."
        )
    return document


# --------------------------------------------------------------------------- #
# Endpoints
# --------------------------------------------------------------------------- #

@router.post("/production", status_code=status.HTTP_202_ACCEPTED)
def start_production(
    project_id: str,
    payload: ProductionRequest | None = None,
    settings: Settings = Depends(get_settings),
) -> dict:
    project = _project(settings, project_id)
    _document(settings, project)
    options = payload or ProductionRequest()
    unknown = [stage for stage in options.stages if stage not in STAGES]
    if unknown:
        raise HTTPException(status_code=422, detail="Unknown stage: " + ", ".join(unknown))
    # The service takes plain options, so it never depends on this request schema.
    stage_options = StageOptions(**options.model_dump(exclude={"resume"}))
    # One run per project: two productions would race on the same assets. A
    # click while one is already running re-attaches the UI to that job instead
    # of refusing, so "Start production" always does something useful.
    for active in job_service.active_jobs(settings):
        if active.get("project_id") == project.id and active.get("kind") == "production":
            current = production_service.latest_run(
                settings, project.id, statuses=("running", "queued", "paused")
            )
            status_now = active["status"]
            if status_now == "paused":
                # A plain Start means "keep going", not "watch a paused job".
                job_service.resume_job(settings, active["id"])
                status_now = "running"
                if current and current["status"] == "paused":
                    production_service.update_run(settings, current["id"], status="running", error="")
            return {
                "run_id": current["id"] if current else "",
                "job_id": active["id"],
                "status": status_now,
                "resumed": True,
                "stages": list(STAGES),
            }

    run = None
    if options.resume:
        run = production_service.latest_run(settings, project.id, statuses=RESUMABLE)
        if run is not None:
            production_service.update_run(
                settings, run["id"], status="running", error="", finished_at=""
            )
    if run is None:
        run = production_service.create_run(settings, project.id, options.model_dump())
    options.resume = True

    job_id = job_service.create_job(
        settings,
        project.id,
        "production",
        f"Full production · {len(story_service.current_document(settings, project).scenes)} scenes",
    )
    production_service.update_run(settings, run["id"], job_id=job_id)
    job_service.run_async(
        settings,
        job_id,
        lambda: run_production(settings, project, run["id"], job_id, stage_options),
    )
    return {
        "run_id": run["id"],
        "job_id": job_id,
        "status": "queued",
        "resumed": bool(run.get("log")),
        "stages": [stage for stage in STAGES if not options.stages or stage in options.stages],
    }


@router.get("/production")
def production_status(
    project_id: str, settings: Settings = Depends(get_settings)
) -> dict:
    project = _project(settings, project_id)
    runs = production_service.list_runs(settings, project.id, limit=5)
    # A run row outlives the worker that wrote it. After a restart (or a crash)
    # it can still say "running" while its job is already failed: settle it here
    # so the drawer stops offering a dead run and Start production is enabled.
    if runs and runs[0]["status"] in {"running", "queued"}:
        run = runs[0]
        job = job_service.get_job(settings, run["job_id"]) if run.get("job_id") else None
        status = (job or {}).get("status")
        if status == "paused":
            runs[0] = production_service.update_run(settings, run["id"], status="paused") or run
        elif status == "completed":
            runs[0] = production_service.update_run(
                settings, run["id"], status="completed", finished_at=utcnow()
            ) or run
        elif status not in {"queued", "running"}:
            error = (job or {}).get("error") or (
                "Production stopped before it finished. Start production again to continue."
            )
            runs[0] = production_service.update_run(
                settings, run["id"], status="failed", error=error, finished_at=utcnow()
            ) or run
    document = story_service.current_document(settings, project)
    run = runs[0] if runs else None
    latest_export = next(
        iter(media_service.list_assets(settings, project.id, asset_type="export")), None
    )
    export = None
    result_export = ((run or {}).get("result") or {}).get("export") or {}
    if result_export.get("url"):
        export = {
            "asset_id": result_export.get("asset_id") or "",
            "url": result_export.get("url") or "",
            "file_path": result_export.get("file_path") or "",
            "duration_sec": result_export.get("duration_sec"),
            "verified": bool(
                (((run or {}).get("result") or {}).get("verification") or {}).get("ok")
            ),
        }
    elif run and run.get("status") == "completed" and run.get("stage") == "export" and latest_export:
        # A run settled after a server restart may have finished without write-
        # ing its result; the exported asset is still the film it produced.
        export = {
            "asset_id": latest_export["id"],
            "url": latest_export["url"],
            "file_path": latest_export["file_path"],
            "duration_sec": latest_export["duration_sec"],
            "verified": bool(
                ((latest_export.get("settings") or {}).get("verification") or {}).get("ok")
            ),
        }
    return {
        "run": run,
        "runs": runs,
        "summary": production_service.summarize_run(run, export),
        "stages": list(STAGES),
        "preflight": production_service.preflight(settings, project, document),
        "checklist": production_service.scene_checklist(settings, project, document),
        "validation": production_service.validate(settings, project, document),
    }


@router.post("/production/{run_id}/cancel")
def cancel_production(
    project_id: str, run_id: str, settings: Settings = Depends(get_settings)
) -> dict:
    project = _project(settings, project_id)
    run = production_service.get_run(settings, project.id, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="Production run not found.")
    if run.get("job_id"):
        job_service.cancel_job(settings, run["job_id"])
    updated = production_service.update_run(
        settings, run_id, status="cancelled", error="Cancelled by the user.", finished_at=utcnow()
    )
    return {"run": updated}
