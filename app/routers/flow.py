"""Guided flow state and asset locks.

`GET /flow` answers one question for the UI: which step am I on, what is done,
what is ready, and what should happen next. Steps can be revisited in any
order; regeneration is allowed unless the asset is locked.

Readiness is not computed here. The production pre-flight and scene checklist
are the source of truth, so the flow bar and the production drawer cannot
disagree about an open review or a stale asset.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from ..config import Settings
from ..deps import get_settings
from ..models.project import Project
from ..models.story import StoryDocument
from ..services import (
    ffmpeg_service,
    image_service,
    lipsync_service,
    lock_service,
    media_service,
    production_service,
    project_store,
    story_service,
    tts_service,
    video_service,
)

router = APIRouter(prefix="/projects/{project_id}", tags=["flow"])

# The pipeline follows the order the work is actually done in: write the script,
# lock it, cast the characters, then draw and animate each scene on one page.
STEP_DEFS = (
    ("story", "Story", "Generate the story. Nothing else starts until the script is locked."),
    (
        "script",
        "Script",
        "Review scene text, action and dialogue. Nothing is generated here: lock the "
        "script, then cast the characters.",
    ),
    (
        "characters",
        "Characters",
        "Generate a reference image for each character so every scene keeps the same face.",
    ),
    (
        "images",
        "Images & clips",
        "Approve one image per scene, then generate that scene's clip on the same card.",
    ),
    ("sound", "Sound & subtitles", "Narration, subtitles and an optional music bed."),
    (
        "preview",
        "Review cut",
        "Optional: play each scene with its picture, voice, subtitles and lip sync "
        "before the final render. It changes nothing by itself.",
    ),
    ("render", "Render", "Assemble the final MP4 locally."),
)

# Review steps never become the "next" action; they are checked by choice.
OPTIONAL_STEPS = {"preview"}


class LockRequest(BaseModel):
    kind: str = Field(min_length=1, max_length=20)
    target_id: str = Field(default="", max_length=80)
    locked: bool = True


class BulkLockRequest(BaseModel):
    step: str = Field(default="all", max_length=20)
    locked: bool = True


def _project(settings: Settings, project_id: str) -> Project:
    try:
        return project_store.fetch_project(settings, project_id)
    except project_store.ProjectNotFound:
        raise HTTPException(status_code=404, detail="Project not found") from None


def _approved(assets: list[dict], key: str) -> set[str]:
    return {asset[key] for asset in assets if asset["status"] == "approved" and asset.get(key)}


def _stale_count(checklist: list[dict], keys: tuple[str, ...]) -> int:
    """How many scene assets production already marked stale."""
    return sum(
        1
        for row in checklist
        for key in keys
        if (row.get(key) or {}).get("status") == "stale"
    )


def _next_action(
    current: str,
    steps: dict[str, dict],
    checks: dict[str, dict],
    document: StoryDocument | None,
) -> dict:
    """One CTA for the step the project should work on next."""
    step = steps[current]
    stats = step.get("stats") or step.get("description") or ""
    if current == "story":
        label = "Generate the story" if document is None else "Open story"
        return {
            "step": "story",
            "kind": "open_story" if document is not None else "generate_story",
            "label": label,
            "detail": stats,
        }
    if current == "script" and document is not None and not checks["script"]["ok"]:
        return {
            "step": "script",
            "kind": "lock_script",
            "label": "Lock script",
            "detail": checks["script"]["detail"],
        }
    if current == "script" and not checks["dialogue"]["ok"]:
        remaining = int(checks["dialogue"].get("remaining") or 0)
        label = (
            f"Review {remaining} dialogue line{'s' if remaining != 1 else ''}"
            if remaining
            else "Review untested dialogue"
        )
        return {
            "step": "script",
            "kind": "review_dialogue",
            "label": label,
            "detail": checks["dialogue"]["detail"],
        }
    if current == "characters":
        if not checks["voices"]["ok"]:
            return {
                "step": "characters",
                "kind": "open_characters",
                "label": "Assign character voices",
                "detail": checks["voices"]["detail"],
            }
        return {
            "step": "characters",
            "kind": "open_characters",
            "label": "Open character references",
            "detail": stats,
        }
    labels = {
        "images": "Open images & clips",
        "sound": "Open sound & subtitles",
        "preview": "Open review cut",
        "render": "Open render",
    }
    return {
        "step": current,
        "kind": f"open_{current}",
        "label": labels.get(current, f"Open {step['title']}"),
        "detail": stats,
    }


def _flow(settings: Settings, project: Project, document: StoryDocument | None) -> dict:
    locks = {(lock["kind"], lock["target_id"]) for lock in lock_service.list_locks(settings, project.id)}
    assets = media_service.list_assets(settings, project.id)
    by_type: dict[str, list[dict]] = {}
    for asset in assets:
        by_type.setdefault(asset["asset_type"], []).append(asset)

    characters = document.characters if document else []
    scenes = document.scenes if document else []
    scene_ids = {scene.id for scene in scenes}

    approved_images = _approved(by_type.get("scene_image", []), "scene_id") & scene_ids
    clips = _approved(by_type.get("scene_clip", []), "scene_id")
    lipsyncs = _approved(by_type.get("scene_lipsync", []), "scene_id")
    approved_clips = (clips | lipsyncs) & scene_ids
    narration_scenes = _approved(by_type.get("narration", []), "scene_id") & scene_ids
    line_scenes = _approved(by_type.get("voice_line", []), "scene_id") & scene_ids
    voiced_scenes = narration_scenes | line_scenes
    subtitles = {a["scene_id"] for a in by_type.get("subtitle", []) if a.get("scene_id")} & scene_ids
    references = _approved(by_type.get("character_reference", []), "character_id")
    music = next((a for a in by_type.get("music", []) if a["status"] == "approved"), None)
    exports = by_type.get("export", [])

    # One lock covers the whole screenplay (the legacy story lock counts too), so
    # locking the script fixes the text for characters, images and clips at once.
    script_locked = ("script", "") in locks or ("story", "") in locks

    # Reuse production's review and checklist instead of growing a second set of
    # readiness rules. `checks` is keyed only for convenient labels below.
    preflight = production_service.preflight(settings, project, document)
    checklist = production_service.scene_checklist(settings, project, document)
    checks = {check["id"]: check for check in preflight["checks"]}
    stale_images = _stale_count(checklist, ("image",))
    stale_clips = _stale_count(checklist, ("clip",))
    stale_voice = _stale_count(checklist, ("voice",))
    stale_subtitles = _stale_count(checklist, ("subtitle",))

    steps: list[dict] = []
    for step_id, title, description in STEP_DEFS:
        locked = False
        done = False
        ready = False
        stale = False
        stats = ""
        action = ""
        note = ""
        blocked_reason = ""
        if step_id == "story":
            done = document is not None
            locked = script_locked
            stats = f"{len(scenes)} scenes · {len(characters)} characters" if document else "no story yet"
            action = "Generate story" if not document else "Regenerate story"
            ready = done and checks["story"]["ok"]
        elif step_id == "script":
            done = document is not None and script_locked
            locked = script_locked
            stats = (
                f"{len(scenes)} scenes · {'locked' if script_locked else 'not locked'}"
                if document
                else "no script yet"
            )
            action = "Lock script" if document and not script_locked else "Unlock script"
            ready = done and checks["dialogue"]["ok"]
            if done and not checks["dialogue"]["ok"]:
                note = checks["dialogue"]["detail"]
        elif step_id == "characters":
            total = len(characters)
            done = total > 0 and all(c.id in references for c in characters)
            locked = total > 0 and all(("character", c.id) in locks for c in characters)
            speaking = int(checks["voices"].get("total") or 0)
            missing_voices = int(checks["voices"].get("remaining") or 0)
            voice_stats = (
                f"{speaking - missing_voices}/{speaking} voices"
                if speaking
                else "no speaking voices"
            )
            stats = f"{len(references & {c.id for c in characters})}/{total} with a reference image · {voice_stats}"
            action = "Generate character references"
            ready = done and checks["voices"]["ok"]
            if done and not checks["voices"]["ok"]:
                note = checks["voices"]["detail"]
        elif step_id == "images":
            total = len(scene_ids)
            done = bool(scene_ids) and scene_ids <= approved_images and scene_ids <= approved_clips
            locked = bool(scene_ids) and all(
                ("image", sid) in locks and ("clip", sid) in locks for sid in scene_ids
            )
            stats = (
                f"{len(approved_images)}/{total} images · "
                f"{len(approved_clips)}/{total} clips · {len(lipsyncs)} lip-synced"
            )
            action = "Generate images and clips"
            stale = bool(stale_images or stale_clips)
            ready = done and not stale
            if stale:
                note = f"{stale_images + stale_clips} stale"
        elif step_id == "sound":
            covered = voiced_scenes | subtitles
            # Music is optional; dialogue/narration or subtitles must cover every scene.
            done = bool(scene_ids) and scene_ids <= covered
            locked = ("soundtrack", "") in locks
            stats = (
                f"{len(voiced_scenes)} voiced · {len(subtitles)} subtitles · "
                f"{'music bed' if music else 'no music bed'}"
            )
            action = "Add narration, subtitles or music"
            stale = bool(stale_voice or stale_subtitles)
            ready = done and not stale
            if stale:
                note = f"{stale_voice + stale_subtitles} stale"
        elif step_id == "preview":
            previews = _approved(by_type.get("scene_preview", []), "scene_id") & scene_ids
            done = bool(scene_ids) and scene_ids <= previews
            stats = f"{len(previews)}/{len(scene_ids)} scenes previewed"
            action = "Play a scene preview"
            ready = done
        else:
            done = bool(exports)
            stats = f"{len(exports)} export(s)" if exports else "not rendered yet"
            action = "Render video" if not exports else "Render again"
            ready = done

        blocked_reason = ""
        if document is None and step_id != "story":
            blocked_reason = "Generate the story first."
        elif step_id in {"characters", "images"} and document is not None and not script_locked:
            blocked_reason = "Lock the script first."

        steps.append(
            {
                "id": step_id,
                "title": title,
                "description": description,
                "done": done,
                "ready": ready,
                "stale": stale,
                "locked": locked,
                "stats": stats,
                "action": action,
                "note": note,
                "optional": step_id in OPTIONAL_STEPS,
                "blocked": bool(blocked_reason),
                "blocked_reason": blocked_reason,
            }
        )

    by_id = {step["id"]: step for step in steps}
    required = [step for step in steps if not step["optional"]]
    # An export is only "ready" when every required earlier step is ready and the
    # pre-flight has no open review. A saved export still counts as done, but the
    # step is amber so the bar never says the film is current when it is not.
    render = by_id["render"]
    prior = [step for step in required if step["id"] != "render"]
    render["ready"] = bool(render["done"] and preflight["ready"] and all(step["ready"] for step in prior))
    render["stale"] = bool(render["done"] and not render["ready"])
    if render["stale"]:
        blocker = next((step for step in prior if not step["done"]), None) or next(
            (step for step in prior if not step["ready"]), None
        )
        render["note"] = (
            f"{blocker['title']} not ready" if blocker else "review changed"
        )

    current = next((step["id"] for step in required if not step["done"]), None)
    if current is None:
        current = next((step["id"] for step in required if not step["ready"]), "render")
    # Casting voices belongs to Characters; do not let finished references skip it.
    if current != "story" and document is not None and script_locked and not checks["voices"]["ok"]:
        current = "characters"

    next_action = _next_action(current, by_id, checks, document)
    return {
        "steps": steps,
        "current": current,
        "next": next_action["label"],
        "next_action": next_action,
        "preflight": preflight,
        "ready": all(step["ready"] for step in required),
        "locks": sorted(
            [{"kind": kind, "target_id": target} for kind, target in locks],
            key=lambda item: (item["kind"], item["target_id"]),
        ),
    }


@router.get("/flow")
def get_flow(project_id: str, settings: Settings = Depends(get_settings)) -> dict:
    project = _project(settings, project_id)
    document = story_service.current_document(settings, project)
    return _flow(settings, project, document)


@router.get("/capabilities")
def capabilities(project_id: str, settings: Settings = Depends(get_settings)) -> dict:
    """Everything the local machine can actually run, per stage."""
    _project(settings, project_id)
    return {
        "text": story_service.story_provider_summary(settings),
        "images": image_service.providers(settings),
        "video": video_service.providers(settings),
        "voice": tts_service.providers(settings),
        "lipsync": lipsync_service.providers(),
        "assembly": ffmpeg_service.status(),
    }


@router.get("/locks")
def list_locks(project_id: str, settings: Settings = Depends(get_settings)) -> dict:
    project = _project(settings, project_id)
    return {"locks": lock_service.list_locks(settings, project.id)}


@router.put("/locks")
def set_lock(
    project_id: str, payload: LockRequest, settings: Settings = Depends(get_settings)
) -> dict:
    project = _project(settings, project_id)
    try:
        result = lock_service.set_lock(
            settings, project.id, payload.kind.strip(), payload.target_id.strip(), payload.locked
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return result


STEP_LOCK_KINDS = {
    "characters": {"character"},
    "images": {"image", "clip"},
    "sound": {"narration", "soundtrack"},
    "all": {"character", "image", "clip", "narration", "soundtrack"},
}


@router.put("/locks/bulk")
def set_bulk_locks(
    project_id: str,
    payload: BulkLockRequest,
    settings: Settings = Depends(get_settings),
) -> dict:
    """Lock every approved asset in a step, or unlock every lock in it."""
    project = _project(settings, project_id)
    step = payload.step.strip().lower() or "all"
    kinds = STEP_LOCK_KINDS.get(step)
    if kinds is None:
        raise HTTPException(status_code=422, detail=f"Unknown lock step: {payload.step}")
    assets = media_service.list_assets(settings, project.id)
    approved = [asset for asset in assets if asset["status"] == "approved"]

    targets: set[tuple[str, str]] = set()
    if payload.locked:
        if "character" in kinds:
            targets.update(
                ("character", asset["character_id"])
                for asset in approved
                if asset["asset_type"] == "character_reference"
                and asset.get("character_id")
            )
        if "image" in kinds:
            targets.update(
                ("image", asset["scene_id"])
                for asset in approved
                if asset["asset_type"] == "scene_image" and asset.get("scene_id")
            )
        if "clip" in kinds:
            targets.update(
                ("clip", asset["scene_id"])
                for asset in approved
                if asset["asset_type"] in {"scene_clip", "scene_lipsync"}
                and asset.get("scene_id")
            )
        if "narration" in kinds:
            targets.update(
                ("narration", asset["scene_id"])
                for asset in approved
                if asset["asset_type"] in {"narration", "voice_line"}
                and asset.get("scene_id")
            )
        if "soundtrack" in kinds:
            if any(asset["asset_type"] == "music" for asset in approved):
                targets.add(("soundtrack", ""))
    else:
        targets.update(
            (lock["kind"], lock["target_id"])
            for lock in lock_service.list_locks(settings, project.id)
            if lock["kind"] in kinds
        )

    for kind, target_id in targets:
        lock_service.set_lock(settings, project.id, kind, target_id, payload.locked)
    return {
        "step": step,
        "locked": payload.locked,
        "count": len(targets),
        "targets": [
            {"kind": kind, "target_id": target_id}
            for kind, target_id in sorted(targets)
        ],
    }
