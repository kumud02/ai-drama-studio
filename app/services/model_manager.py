"""Compatibility, recommendation, storage planning and model views.

The registry is data; this module answers the questions the setup screen and
the generation pipeline ask: can this model run here, which model should I use
for this task, how much would installing it cost, and how long did it actually
take locally.
"""

from __future__ import annotations

from ..config import Settings
from . import benchmark_service, hardware_service, model_registry

STAGING_RATIO = 0.25  # temporary space for a download before installation
QUALITY_RANK = {"lightweight": 0, "compact": 1, "standard": 2, "high": 3}
STATUS_LABELS = {
    "installed": "Installed",
    "available": "Available",
    "setup_required": "Setup required",
    "download_required": "Download required",
    "insufficient_storage": "Insufficient storage",
    "incompatible_ram": "Needs more RAM",
    "not_integrated": "Not integrated",
    "unsupported": "Unsupported",
}
CATEGORY_LABELS = {
    "text": "Text",
    "image": "Images",
    "video": "Video",
    "audio": "Audio",
    "lipsync": "Lip sync",
    "music": "Music",
    "upscale": "Upscaling",
}


def _fmt_bytes(value: int) -> str:
    size = float(max(0, int(value)))
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024 or unit == "TB":
            return f"{size:.1f} {unit}" if unit != "B" else f"{int(size)} B"
        size /= 1024
    return f"{size:.1f} TB"


def required_bytes(spec: model_registry.ModelSpec) -> int:
    """Download plus staging space; installed models need nothing."""
    if spec.installed:
        return 0
    staging = int(spec.download_bytes * STAGING_RATIO)
    return max(spec.min_free_bytes, spec.download_bytes + staging)


def compatibility(
    spec: model_registry.ModelSpec,
    hardware: dict,
    free_bytes: int | None = None,
) -> dict:
    """Hardware/storage verdict for one model, with human-readable reasons."""
    free = (
        int(free_bytes)
        if free_bytes is not None
        else int(hardware.get("storage", {}).get("free_bytes") or 0)
    )
    ram_gb = float(hardware.get("ram_gb") or 0)
    need = required_bytes(spec)
    reasons: list[str] = []
    if spec.integration != "integrated":
        status = "not_integrated"
        reasons.append(spec.notes or "No supported integration is available.")
    elif spec.min_ram_gb and ram_gb < spec.min_ram_gb:
        status = "incompatible_ram"
        reasons.append(
            f"Needs at least {spec.min_ram_gb} GB RAM; this Mac reports {ram_gb:g} GB."
        )
    elif need and free < need:
        status = "insufficient_storage"
        reasons.append(
            f"Insufficient storage. Required {_fmt_bytes(need)}, "
            f"{_fmt_bytes(free)} available. Free {_fmt_bytes(need - free)}."
        )
    elif spec.installed:
        status = "installed"
        reasons.append("Detected on this Mac and ready to use.")
    elif spec.download_bytes > 0:
        status = "download_required"
        reasons.append(
            f"Install needs {_fmt_bytes(need)} including temporary staging space."
        )
    else:
        status = "setup_required"
        reasons.extend(f"Setup step: {step}" for step in spec.setup)
        if not spec.setup:
            reasons.append("The runtime for this model was not found on this Mac.")
    return {
        "status": status,
        "status_label": STATUS_LABELS.get(status, status),
        "compatible": status in {"installed", "available", "download_required", "setup_required"},
        "reasons": reasons,
        "required_free_bytes": need,
        "free_bytes": free,
    }


def _estimate_for(settings: Settings, spec: model_registry.ModelSpec) -> dict | None:
    kind = {"image": "image", "video": "video"}.get(spec.category)
    if not kind or not spec.installed:
        return None
    return benchmark_service.estimate(settings, spec.provider, kind)


def view(settings: Settings) -> dict:
    """Hardware plus every catalogued model, evaluated and benchmarked."""
    hardware = hardware_service.report(settings)
    free = int(hardware.get("storage", {}).get("free_bytes") or 0)
    specs = model_registry.list_models(settings)
    models = []
    for spec in specs:
        entry = spec.as_dict()
        entry.update(compatibility(spec, hardware, free))
        estimate = _estimate_for(settings, spec)
        entry["estimate"] = estimate
        entry["estimate_text"] = benchmark_service.estimate_text(estimate)
        models.append(entry)
    model_storage = sum(
        spec.installed_bytes for spec in specs if spec.installed and spec.installed_bytes
    )
    summary = {
        "total": len(models),
        "installed": sum(1 for item in models if item["status"] == "installed"),
        "compatible": sum(1 for item in models if item["compatible"]),
        "not_integrated": sum(
            1 for item in models if item["status"] == "not_integrated"
        ),
        "model_storage_bytes": model_storage,
        "free_bytes": free,
        "profile": hardware.get("profile")
        or hardware_service.profile_for_ram(float(hardware.get("ram_gb") or 0)),
    }
    return {
        "hardware": hardware,
        "summary": summary,
        "categories": CATEGORY_LABELS,
        "status_labels": STATUS_LABELS,
        "models": models,
    }


TASKS: dict[str, dict] = {
    "video_clip": {
        "label": "Generate video clip",
        "category": "video",
        "capabilities": (),
        "exclude": (),
    },
    "scene_image": {
        "label": "Generate scene image",
        "category": "image",
        "capabilities": (),
        "exclude": ("text_in_image", "transparent", "typography"),
    },
    "character_reference": {
        "label": "Generate character reference",
        "category": "image",
        "capabilities": ("character_reference",),
        "exclude": (),
    },
    "poster": {
        "label": "Poster / thumbnail",
        "category": "image",
        "capabilities": ("text_in_image",),
        "exclude": (),
    },
    "text_design": {
        "label": "Text-based design",
        "category": "image",
        "capabilities": ("typography",),
        "exclude": (),
    },
    "transparent_png": {
        "label": "Transparent PNG",
        "category": "image",
        "capabilities": ("transparent",),
        "exclude": (),
    },
    "voice_over": {
        "label": "Voice / narration",
        "category": "audio",
        "capabilities": (),
        "exclude": (),
    },
    "story": {"label": "Story and script", "category": "text", "capabilities": (), "exclude": ()},
}


def _task_models(view_data: dict, rule: dict) -> list[dict]:
    result = []
    for model in view_data["models"]:
        if model["category"] != rule["category"]:
            continue
        if any(required not in model["capabilities"] for required in rule["capabilities"]):
            continue
        if any(blocked in model["capabilities"] for blocked in rule["exclude"]):
            continue
        result.append(model)
    return result


def _rank_key(model: dict) -> tuple:
    estimate = model.get("estimate") or {}
    seconds = estimate.get("seconds")
    return (
        0 if model["installed"] else 1,
        -QUALITY_RANK.get(model.get("quality", ""), 0),
        seconds if seconds is not None else float("inf"),
        model.get("download_bytes") or model.get("installed_bytes") or 0,
    )


def video_presets(
    hardware: dict, *, width: int = 1080, height: int = 1920, model: dict | None = None
) -> list[dict]:
    """Draft/Standard/High resolutions that fit this Mac's RAM.

    The long side is capped by RAM; the short side keeps the project's aspect
    ratio. A 16 GB Mac stays at 576 px long side, while 24 GB+ can target
    1024 × 576 for a 5-second clip.
    """
    project_long = max(int(width or 1080), int(height or 1920))
    ram_gb = float(hardware.get("ram_gb") or 0)
    high_ok = ram_gb >= 24 or (model or {}).get("provider") == "mock"

    def dims(side: int) -> tuple[int, int]:
        side = max(32, min(side, project_long))
        if (width or 1080) >= (height or 1920):
            short = int(round(side * (height or 1920) / (width or 1080) / 32) * 32)
            return side, max(32, short)
        short = int(round(side * (width or 1080) / (height or 1920) / 32) * 32)
        return max(32, short), side

    draft_w, draft_h = dims(512)
    standard_w, standard_h = dims(576)
    high_w, high_h = dims(1024)
    return [
        {
            "id": "draft",
            "label": "Draft",
            "width": draft_w,
            "height": draft_h,
            "frames": 81,
            "available": True,
            "detail": "Lower resolution and fewer frames; test motion and composition.",
        },
        {
            "id": "standard",
            "label": "Standard",
            "width": standard_w,
            "height": standard_h,
            "frames": 121,
            "available": True,
            "detail": "Balanced quality and time; the default for compatible hardware.",
        },
        {
            "id": "high",
            "label": "High Quality",
            "width": high_w,
            "height": high_h,
            "frames": 121,
            "available": high_ok,
            "detail": (
                "Highest resolution this Mac is likely to fit."
                if high_ok
                else f"Needs 24 GB RAM; this Mac reports {ram_gb:g} GB."
            ),
        },
    ]


def recommend(settings: Settings, task: str, *, width: int = 0, height: int = 0) -> dict:
    rule = TASKS.get(task)
    if rule is None:
        raise KeyError(task)
    data = view(settings)
    task_models = _task_models(data, rule)
    compatible = [
        model
        for model in task_models
        if model["compatible"] and model["integration"] == "integrated"
    ]
    compatible.sort(key=_rank_key)
    if compatible:
        best = compatible[0]
        reason = (
            "Installed on this Mac and compatible."
            if best["installed"]
            else "Compatible with this Mac; setup is required before use."
        )
        result = {
            "task": task,
            "label": rule["label"],
            "model": best,
            "reason": reason,
            "alternatives": [model["id"] for model in compatible[1:]],
        }
    else:
        catalogued = [model for model in task_models if model["integration"] != "integrated"]
        if catalogued:
            reason = (
                "No integrated model supports this task. "
                + ", ".join(model["name"] for model in catalogued)
                + " is catalogued but marked Not integrated."
            )
        else:
            reason = "No compatible model for this task on this Mac."
        result = {
            "task": task,
            "label": rule["label"],
            "model": None,
            "reason": reason,
            "alternatives": [model["id"] for model in task_models],
        }
    if rule["category"] == "video":
        result["presets"] = video_presets(
            data["hardware"],
            width=width or 1080,
            height=height or 1920,
            model=result.get("model"),
        )
    return result


def storage_plan(settings: Settings, target_id: str, remove_ids: list[str] | None = None) -> dict:
    """Space math for installing one model, optionally replacing another."""
    hardware = hardware_service.report(settings)
    free = int(hardware.get("storage", {}).get("free_bytes") or 0)
    specs = model_registry.list_models(settings)
    target = next((spec for spec in specs if spec.id == target_id), None)
    if target is None:
        raise KeyError(target_id)
    remove_set = {item for item in (remove_ids or []) if item and item != target_id}
    removing = [spec for spec in specs if spec.id in remove_set and spec.installed]
    reclaim = sum(spec.installed_bytes for spec in removing)
    staging = int(target.download_bytes * STAGING_RATIO)
    required = target.download_bytes + staging if not target.installed else 0
    after = free + reclaim - required
    blockers: list[str] = []
    if target.integration != "integrated":
        blockers.append(
            "This model is not integrated, so it cannot be installed or used by this app."
        )
    elif not target.installed and target.download_bytes == 0:
        blockers.append(
            "This model is installed by its own tool or checkout; the app does not "
            "download it automatically."
        )
    if required > free + reclaim:
        blockers.append(
            f"Insufficient storage. Required {_fmt_bytes(required)}, "
            f"{_fmt_bytes(free + reclaim)} available. "
            f"Free {_fmt_bytes(required - free - reclaim)} before installing."
        )
    return {
        "model": target.as_dict(),
        "free_bytes": free,
        "download_bytes": target.download_bytes,
        "staging_bytes": staging,
        "required_bytes": required,
        "reclaim_bytes": reclaim,
        "free_after_bytes": after,
        "enough": required <= free + reclaim,
        "removing": [spec.id for spec in removing],
        "removal_requires_confirmation": True,
        "deleted_before_download": False,
        "blockers": blockers,
        "steps": [
            "Verify free space including staging",
            "Download the replacement model",
            "Verify file integrity and that the model can load",
            "Ask before removing the previous model and show the space it frees",
        ],
    }


def install_state(settings: Settings, model_id: str) -> dict:
    """Honest answer to 'can the app install this for me?'."""
    spec = model_registry.by_id(settings, model_id)
    if spec is None:
        raise KeyError(model_id)
    if spec.installed:
        return {"status": "installed", "model": spec.as_dict(), "detail": "Already usable."}
    if spec.integration != "integrated":
        return {
            "status": "not_integrated",
            "model": spec.as_dict(),
            "detail": "This model is marked Not integrated and cannot be installed by the app.",
        }
    return {
        "status": "setup_required",
        "model": spec.as_dict(),
        "detail": (
            "This model is managed by its own app or checkout, so the app does not "
            "download it automatically."
        ),
        "steps": list(spec.setup),
    }
