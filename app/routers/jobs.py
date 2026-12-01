"""Job status endpoints (polled by the UI while a local model works)."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException, Query

from ..config import Settings
from ..deps import get_settings
from ..services import job_service

router = APIRouter(prefix="/jobs", tags=["jobs"])


@router.get("/active")
def active_jobs(settings: Settings = Depends(get_settings)) -> dict:
    """Jobs still queued or running, so a reloaded page can cancel them."""
    return {"jobs": job_service.active_jobs(settings)}


@router.get("")
def recent_jobs(
    project_id: str | None = Query(default=None),
    limit: int = Query(default=25, ge=1, le=100),
    settings: Settings = Depends(get_settings),
) -> dict:
    """Recent generation jobs with measured runtime, newest first."""
    return {"jobs": job_service.list_jobs(settings, project_id, limit)}


@router.get("/{job_id}")
def get_job(job_id: str, settings: Settings = Depends(get_settings)) -> dict:
    try:
        job_id = str(uuid.UUID(job_id))
    except ValueError:
        raise HTTPException(status_code=404, detail="Job not found") from None
    job = job_service.get_job(settings, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found")
    return job


@router.post("/{job_id}/cancel")
def cancel_job(job_id: str, settings: Settings = Depends(get_settings)) -> dict:
    try:
        job_id = str(uuid.UUID(job_id))
    except ValueError:
        raise HTTPException(status_code=404, detail="Job not found") from None
    job = job_service.cancel_job(settings, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found")
    return job


@router.post("/{job_id}/pause")
def pause_job(job_id: str, settings: Settings = Depends(get_settings)) -> dict:
    """Hold the job at its next checkpoint; work already done is kept."""
    try:
        job_id = str(uuid.UUID(job_id))
    except ValueError:
        raise HTTPException(status_code=404, detail="Job not found") from None
    job = job_service.pause_job(settings, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found")
    return job


@router.post("/{job_id}/resume")
def resume_job(job_id: str, settings: Settings = Depends(get_settings)) -> dict:
    """Let a paused job continue where it stopped."""
    try:
        job_id = str(uuid.UUID(job_id))
    except ValueError:
        raise HTTPException(status_code=404, detail="Job not found") from None
    job = job_service.resume_job(settings, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found")
    return job


@router.post("/{job_id}/reset")
def reset_job(job_id: str, settings: Settings = Depends(get_settings)) -> dict:
    """Stop waiting for a job now, even if its engine is wedged."""
    try:
        job_id = str(uuid.UUID(job_id))
    except ValueError:
        raise HTTPException(status_code=404, detail="Job not found") from None
    job = job_service.reset_job(settings, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found")
    return job
