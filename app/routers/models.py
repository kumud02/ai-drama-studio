"""Hardware-aware model catalogue, recommendations and local benchmarks."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from ..config import Settings
from ..deps import get_settings
from ..services import benchmark_service, hardware_service, model_manager, model_registry

router = APIRouter(prefix="/models", tags=["models"])


@router.get("/hardware")
def hardware(settings: Settings = Depends(get_settings)) -> dict:
    """RAM, free storage, chip, macOS version, Metal and the RAM profile."""
    report = hardware_service.report(settings)
    try:
        specs = model_registry.list_models(settings)
        report["model_storage_bytes"] = sum(
            spec.installed_bytes for spec in specs if spec.installed
        )
    except Exception:  # noqa: BLE001 - detection is best effort
        report["model_storage_bytes"] = 0
    return report


@router.get("")
@router.get("/registry")
def registry(settings: Settings = Depends(get_settings)) -> dict:
    """Every catalogued model with status, compatibility and local estimate."""
    data = model_manager.view(settings)
    data["tasks"] = [
        {"id": task_id, "label": rule["label"]} for task_id, rule in model_manager.TASKS.items()
    ]
    return data


@router.get("/recommended")
def recommended(
    task: str = Query(default="video_clip", max_length=40),
    width: int = Query(default=0, ge=0, le=8192),
    height: int = Query(default=0, ge=0, le=8192),
    settings: Settings = Depends(get_settings),
) -> dict:
    """The best compatible model for one task, plus alternates and presets."""
    try:
        return model_manager.recommend(settings, task, width=width, height=height)
    except KeyError:
        raise HTTPException(status_code=404, detail=f"Unknown task: {task}") from None


@router.get("/benchmarks")
def benchmarks(
    model_id: str = Query(default="", max_length=160),
    kind: str = Query(default="", max_length=20),
    limit: int = Query(default=50, ge=1, le=200),
    settings: Settings = Depends(get_settings),
) -> dict:
    rows = benchmark_service.list_benchmarks(
        settings, model_id=model_id, kind=kind, limit=limit
    )
    return {"benchmarks": rows, "count": len(rows)}


@router.get("/estimate")
def estimate(
    model_id: str = Query(..., min_length=1, max_length=160),
    kind: str = Query(..., min_length=1, max_length=20),
    width: int = Query(default=0, ge=0, le=8192),
    height: int = Query(default=0, ge=0, le=8192),
    frames: int = Query(default=0, ge=0, le=10000),
    settings: Settings = Depends(get_settings),
) -> dict:
    found = benchmark_service.estimate(
        settings, model_id, kind, width=width, height=height, frames=frames
    )
    return {
        "model_id": model_id,
        "kind": kind,
        "estimate": found,
        "estimate_text": benchmark_service.estimate_text(found),
    }


@router.get("/storage-plan")
def storage_plan(
    model_id: str = Query(..., min_length=1, max_length=160),
    remove: list[str] = Query(default_factory=list),
    settings: Settings = Depends(get_settings),
) -> dict:
    """Space needed to install, what a replacement would free, and blockers."""
    try:
        return model_manager.storage_plan(settings, model_id, remove)
    except KeyError:
        raise HTTPException(status_code=404, detail="Model not found") from None


class SwitchRequest(BaseModel):
    target_model_id: str = Field(min_length=1, max_length=160)
    remove_model_ids: list[str] = Field(default_factory=list, max_length=20)


@router.post("/switch")
def switch_model(payload: SwitchRequest, settings: Settings = Depends(get_settings)) -> dict:
    """Plan a switch; never deletes anything, and refuses an unavailable target."""
    try:
        plan = model_manager.storage_plan(
            settings, payload.target_model_id, payload.remove_model_ids
        )
    except KeyError:
        raise HTTPException(status_code=404, detail="Model not found") from None
    if plan["blockers"]:
        return JSONResponse(status_code=409, content=plan)
    if not plan["model"]["installed"]:
        return JSONResponse(
            status_code=409,
            content={
                **plan,
                "blockers": [
                    "No supported automatic installation exists for this model; "
                    "set it up with its own tool first."
                ],
            },
        )
    return {"status": "planned", **plan}


@router.post("/{model_id}/install")
def install(model_id: str, settings: Settings = Depends(get_settings)) -> dict:
    """Install only when the app has a real, supported installation path."""
    try:
        state = model_manager.install_state(settings, model_id)
    except KeyError:
        raise HTTPException(status_code=404, detail="Model not found") from None
    if state["status"] == "installed":
        return state
    return JSONResponse(status_code=409, content=state)


@router.get("/{model_id}")
def model(model_id: str, settings: Settings = Depends(get_settings)) -> dict:
    data = model_manager.view(settings)
    for entry in data["models"]:
        if entry["id"] == model_id:
            return entry
    raise HTTPException(status_code=404, detail="Model not found")
