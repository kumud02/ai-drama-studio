"""Health and provider discovery endpoints."""

from __future__ import annotations

import time

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from ..config import APP_NAME, APP_VERSION, Settings
from ..deps import get_settings
from ..services import (
    ai_log_service,
    cloud_llm_service,
    ffmpeg_service,
    image_service,
    ollama_service,
    project_admin,
    sound_service,
    tools_service,
    tts_service,
    video_service,
)

router = APIRouter(tags=["system"])


def _providers(settings: Settings) -> list[dict]:
    return [ollama_service.status(settings), ffmpeg_service.status()]


@router.get("/health")
def health(settings: Settings = Depends(get_settings)) -> dict:
    """Fast status check used by the dashboard (all checks are short-timeout)."""
    providers = _providers(settings)
    return {
        "status": "ok",
        "app": APP_NAME,
        "version": APP_VERSION,
        "data_dir": str(settings.data_dir),
        "database": "ok" if settings.db_path.exists() else "missing",
        "providers": {p["id"]: p for p in providers},
    }


@router.get("/storage")
def storage_overview(settings: Settings = Depends(get_settings)) -> dict:
    """Disk use per project and in the Trash, plus free space on the disk."""
    return project_admin.storage_report(settings)


@router.get("/tools")
def tools(refresh: bool = False, settings: Settings = Depends(get_settings)) -> dict:
    """Every local engine, its health, and this Mac's current CPU/memory use."""
    return tools_service.snapshot(settings, refresh=refresh)


@router.post("/tools/start-missing")
def tools_start_missing(settings: Settings = Depends(get_settings)) -> dict:
    """Try the safe start action for every tool that is installed but stopped."""
    return tools_service.start_missing(settings)


@router.post("/tools/{tool_id}/start")
def tools_start(tool_id: str, settings: Settings = Depends(get_settings)) -> dict:
    try:
        return tools_service.start_tool(settings, tool_id)
    except tools_service.ToolActionError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/tools/{tool_id}/stop")
def tools_stop(tool_id: str, settings: Settings = Depends(get_settings)) -> dict:
    try:
        return tools_service.stop_tool(settings, tool_id)
    except tools_service.ToolActionError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/providers")
def providers(settings: Settings = Depends(get_settings)) -> dict:
    return {
        "providers": _providers(settings),
        "story_providers": story_providers(settings)["providers"],
        "image_providers": image_service.providers(settings),
        "video_providers": video_service.providers(settings),
        "tts_providers": tts_service.providers(settings),
        **sound_service.providers(settings),
        "sfx_kinds": [{"id": key, "name": value} for key, value in sound_service.SFX_KINDS.items()],
    }


def _ollama_story_provider(info: dict) -> dict:
    completion = [
        model["name"]
        for model in info.get("model_details", [])
        if "completion" in (model.get("capabilities") or [])
    ]
    ranked = ollama_service.rank_models(completion)
    best = ranked[0]["name"] if ranked else ""
    return {
        "id": "ollama",
        "name": "Ollama (local)",
        "available": info["available"],
        "mode": "local",
        "base_url": info["base_url"],
        "key_env": "",
        "key_present": True,
        "models": completion,
        "default_model": best,
        "ranked_models": ranked[:10],
        "pricing": "free — runs locally on this Mac",
        "detail": info["detail"],
    }


@router.get("/story/providers")
def story_providers(settings: Settings = Depends(get_settings)) -> dict:
    """Every story provider, with key presence and honest pricing notes."""
    ollama = ollama_service.status(settings)
    return {
        "providers": [
            _ollama_story_provider(ollama),
            *cloud_llm_service.providers(settings),
            {
                "id": "mock",
                "name": "Mock story (development)",
                "available": True,
                "mode": "local",
                "base_url": "",
                "key_env": "",
                "key_present": True,
                "models": ["mock"],
                "default_model": "mock",
                "pricing": "free — fixed sample story, no model needed",
                "detail": "Always available; writes a fixed sample story.",
            },
        ]
    }


class StoryProviderTestRequest(BaseModel):
    provider: str = Field(min_length=1, max_length=20)
    model: str = Field(default="", max_length=120)
    project_id: str | None = Field(default=None, max_length=64)


@router.post("/story/providers/test")
def test_story_provider(
    payload: StoryProviderTestRequest, settings: Settings = Depends(get_settings)
) -> dict:
    """Cheap check: lists models (cloud) or round-trips one word (Ollama)."""
    provider = payload.provider.strip().lower()
    if provider == "mock":
        return {"ok": True, "provider": "mock", "detail": "Mock needs no key or model."}
    started = time.monotonic()
    if provider == "ollama":
        info = ollama_service.status(settings)
        if not info["available"]:
            result = {"ok": False, "provider": "ollama", "detail": info["detail"]}
        else:
            model = payload.model or (info["models"][0] if info["models"] else "")
            result = ollama_service.test_model(settings, model)
    else:
        result = cloud_llm_service.test_provider(settings, provider, payload.model.strip())
    ai_log_service.record(
        settings,
        project_id=payload.project_id,
        kind="provider-test",
        provider=provider,
        model=payload.model or "",
        request=payload.model or "models",
        response=str(result.get("detail", "")),
        error="" if result.get("ok") else str(result.get("detail", "")),
        duration_ms=int((time.monotonic() - started) * 1000),
    )
    return result


@router.get("/models/ollama")
def ollama_models(settings: Settings = Depends(get_settings)) -> dict:
    """Installed models, with capabilities so the UI can hide image-only models."""
    info = ollama_service.status(settings)
    return {
        "available": info["available"],
        "base_url": info["base_url"],
        "models": info["models"],
        "details": info["model_details"],
        "completion_models": [m["name"] for m in ollama_service.completion_models(settings)],
        "recommended": ollama_service.recommended_model(settings),
        "detail": info["detail"],
    }


class ModelTestRequest(BaseModel):
    model: str = Field(min_length=1, max_length=120)


@router.post("/models/ollama/test")
def test_ollama_model(
    payload: ModelTestRequest, settings: Settings = Depends(get_settings)
) -> dict:
    """Ask the selected model for a one-word answer to prove it really works."""
    model = payload.model.strip()
    if model == "mock":
        return {"ok": True, "model": model, "detail": "Mock provider needs no model.", "latency_ms": 0}
    return ollama_service.test_model(settings, model)
