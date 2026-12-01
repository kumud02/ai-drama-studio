"""Effective engine choice for a scene generation request.

Precedence is deliberate and matches the scene cards:

1. a per-scene override saved in ``project_settings``;
2. the project's saved default;
3. the best compatible installed model for the task.

An explicit provider in the API request bypasses this module entirely, so a
caller that already chose an engine keeps it. Nothing here writes settings,
deletes assets or regenerates an existing take.
"""

from __future__ import annotations

import time

from ..config import Settings
from . import generation_settings, image_service, model_manager, video_service

# task -> (category, provider field, model field)
TASKS = {
    "scene_image": ("image", "image_provider", "image_model"),
    "video_clip": ("video", "video_provider", ""),
    "character_reference": ("image", "image_provider", "image_model"),
}


def available_providers(settings: Settings, category: str) -> set[str]:
    providers = (
        image_service.providers(settings)
        if category == "image"
        else video_service.providers(settings)
    )
    return {item["id"] for item in providers if item.get("available")}


def _stored_choice(
    settings: Settings, project_id: str, scene_id: str, provider_field: str, model_field: str
) -> tuple[str, str, str]:
    """Per-scene override, then project default, with empty fields ignored."""
    data = generation_settings.get_all(settings, project_id)
    defaults = data.get("defaults") or {}
    scene = (data.get("scenes") or {}).get(scene_id) or {}
    if scene.get(provider_field):
        model = scene.get(model_field, "")
        # A scene that only switches provider uses that provider's own default,
        # not a model filename recorded for another engine.
        if not model and scene[provider_field] == defaults.get(provider_field):
            model = defaults.get(model_field, "")
        return scene[provider_field], model, "scene"
    if defaults.get(provider_field):
        return defaults[provider_field], defaults.get(model_field, ""), "project"
    return "", "", ""


_RECOMMENDED_TTL = 30.0
_recommended_cache: dict[tuple[str, str], tuple[float, dict | None]] = {}


def _recommended_model(settings: Settings, task: str) -> dict | None:
    """One recommendation per project/task for a batch, not one per scene."""
    key = (str(settings.data_dir), task)
    now = time.monotonic()
    cached = _recommended_cache.get(key)
    if cached is not None and now - cached[0] < _RECOMMENDED_TTL:
        return cached[1]
    try:
        model = model_manager.recommend(settings, task).get("model")
    except Exception:  # noqa: BLE001 - a missing runtime must not break generation
        model = None
    if len(_recommended_cache) > 32:
        _recommended_cache.clear()
    _recommended_cache[key] = (now, model)
    return model


def _runtime_model(settings: Settings, category: str, provider: str, model: dict) -> str:
    candidate = str(model.get("runtime_model") or "")
    if category != "image" or provider != "draw-things" or not candidate:
        return candidate
    # Draw Things address models by their downloaded filename. Fall back to the
    # engine's own preferred model if the filenames do not match.
    try:
        status = image_service.drawthings_status()
    except Exception:  # noqa: BLE001
        return candidate
    known = {item["id"] for item in status.get("models", [])}
    return candidate if candidate in known else str(status.get("default_model") or "")


def resolve(
    settings: Settings,
    project_id: str,
    scene_id: str = "",
    task: str = "scene_image",
    *,
    available: set[str] | None = None,
) -> dict:
    """Provider/model to use for a request that did not choose one."""
    category, provider_field, model_field = TASKS[task]
    usable = available if available is not None else available_providers(settings, category)
    provider, model, source = _stored_choice(
        settings, project_id, scene_id, provider_field, model_field
    )
    if provider and provider not in usable:
        provider, model, source = "", "", ""
    if provider:
        return {
            "task": task,
            "provider": provider,
            "model": model,
            "source": source,
            "reason": "Saved generation choice.",
        }

    recommended = _recommended_model(settings, task)
    if recommended and recommended.get("provider") in usable:
        provider = str(recommended["provider"])
        model = _runtime_model(settings, category, provider, recommended)
        return {
            "task": task,
            "provider": provider,
            "model": model,
            "source": "recommended",
            "reason": f"Recommended: {recommended.get('name') or provider}.",
        }
    return {
        "task": task,
        "provider": "",
        "model": "",
        "source": "none",
        "reason": "No compatible model is available for this task.",
    }
