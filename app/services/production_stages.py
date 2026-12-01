"""Full production: the stage runner behind the production endpoints.

One run walks the stages in dependency order and reuses anything current:

    references -> images -> clips -> voice -> subtitles -> music -> validate -> export

Each stage is ensure-style (fingerprints), so starting production again only does
the missing or stale work. The run is persisted with a cursor and a readable log,
so a failed or paused run resumes from where it stopped.

The router parses the request into StageOptions and passes it here, so no router
imports another router.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable

from ..config import Settings
from ..database import utcnow
from ..models.project import Project
from . import (
    assembly_service,
    character_image_service,
    dialogue_drafts,
    job_service,
    lock_service,
    media_service,
    model_selection,
    narration_service,
    production_service,
    render_service,
    scene_media_service,
    story_service,
    subtitle_service,
)

STAGES = (
    "references",
    "images",
    "clips",
    "voice",
    "subtitles",
    "music",
    "validate",
    "export",
)


@dataclass(frozen=True)
class StageOptions:
    """What a run should do, independent of the HTTP request schema."""

    stages: list[str] = field(default_factory=list)
    auto_approve: bool = True
    image_provider: str = ""
    image_model: str = ""
    video_provider: str = ""
    voice_provider: str = ""
    transition: str = "cut"
    transition_sec: float | None = None
    allow_partial_export: bool = False


def _document(settings: Settings, project: Project):
    document = story_service.current_document(settings, project)
    if document is None or not document.scenes:
        raise RuntimeError("Generate a story with at least one scene first.")
    return document


def _ready_asset(settings: Settings, project: Project, asset_type: str, scene_id: str) -> dict | None:
    """An existing approved/ready take, whatever engine drew it."""
    for asset in media_service.list_assets(
        settings, project.id, asset_type=asset_type, scene_id=scene_id
    ):
        if asset["status"] in {"approved", "ready"} and asset.get("provider"):
            return asset
    return None


def _image_engine(
    settings: Settings,
    project: Project,
    options: StageOptions,
    scene_id: str = "",
    task: str = "scene_image",
) -> tuple[str, str]:
    """Explicit request → existing take → saved choice → recommendation."""
    if options.image_provider:
        return options.image_provider, options.image_model
    if scene_id:
        existing = _ready_asset(settings, project, "scene_image", scene_id)
        if existing:
            return existing.get("provider") or "", existing.get("model") or ""
    picked = model_selection.resolve(settings, project.id, scene_id, task)
    if not picked["provider"]:
        raise RuntimeError("No compatible image model is available for production.")
    return picked["provider"], picked["model"]


def _video_engine(
    settings: Settings, project: Project, options: StageOptions, scene_id: str
) -> str:
    """Explicit request → existing clip → saved choice → recommendation."""
    if options.video_provider:
        return options.video_provider
    existing = _ready_asset(settings, project, "scene_clip", scene_id)
    if existing:
        return existing.get("provider") or ""
    picked = model_selection.resolve(settings, project.id, scene_id, "video_clip")
    if not picked["provider"]:
        raise RuntimeError("No compatible video model is available for production.")
    return picked["provider"]


def _note_factory(settings: Settings, run_id: str, job_id: str, stage: str):
    def note(
        action: str,
        message: str,
        *,
        scene_id: str = "",
        ok: bool = True,
        done: int = 0,
        total: int = 0,
    ) -> None:
        production_service.append_log(
            settings,
            run_id,
            {
                "stage": stage,
                "action": action,
                "message": message,
                "scene_id": scene_id,
                "ok": ok,
                "at": utcnow(),
            },
        )
        job_service.update_job(settings, job_id, message=f"{stage}: {message}")
        if total:
            job_service.set_progress(settings, message, done, total, job_id=job_id)

    return note


# --------------------------------------------------------------------------- #
# Stage implementations
# --------------------------------------------------------------------------- #

def _stage_references(settings, project, options: StageOptions, note) -> int:
    """Draw a reference sheet for every character that has none, then keep it."""
    document = _document(settings, project)
    approved = {
        asset["character_id"]
        for asset in media_service.list_assets(
            settings, project.id, asset_type="character_reference"
        )
        if asset["status"] == "approved" and asset.get("character_id")
    }
    generated = 0
    provider, model = _image_engine(
        settings, project, options, task="character_reference"
    )
    for index, character in enumerate(document.characters, start=1):
        job_service.check_cancel()
        if character.id in approved:
            note("reused", f"{character.name or character.id}: reference already approved", done=index, total=len(document.characters))
            continue
        if lock_service.is_locked(settings, project.id, "character", character.id):
            note("skipped", f"{character.id}: character is locked", ok=False, done=index, total=len(document.characters))
            continue
        note("rendering", f"{character.name or character.id}: drawing a reference sheet", done=index - 1, total=len(document.characters))
        character_image_service.run_character_image(
            settings,
            project,
            character.id,
            provider,
            model,
        )
        generated += 1
        note("generated", f"{character.name or character.id}: reference approved", done=index, total=len(document.characters))
    return generated


def _stage_images(settings, project, options: StageOptions, note) -> int:
    document = _document(settings, project)
    generated = 0
    failures: list[str] = []
    total = len(document.scenes)
    for index, scene in enumerate(document.scenes, start=1):
        job_service.check_cancel()
        if lock_service.is_locked(settings, project.id, "image", scene.id):
            note("skipped", f"{scene.id}: image is locked", scene_id=scene.id, ok=False, done=index, total=total)
            continue
        provider, model = _image_engine(settings, project, options, scene.id)

        def generate(scene=scene, provider=provider, model=model) -> dict:
            # Say what is happening before the (long) engine call, so the drawer
            # and the job bar never look idle while one image is being drawn.
            note("rendering", f"{scene.id}: drawing the image…", scene_id=scene.id, done=index - 1, total=total)
            return scene_media_service.generate_scene_image(
                settings,
                project,
                story_service.current_document(settings, project),
                scene,
                provider,
                model,
                "",
            )

        try:
            result = production_service.ensure_scene_image(
                settings,
                project,
                document,
                scene,
                provider=provider,
                model=model,
                prompt="",
                generate=generate,
            )
        except Exception as exc:  # noqa: BLE001 - one scene must not stop the batch
            failures.append(scene.id)
            note("failed", f"{scene.id}: image failed — {str(exc)[:200]}", scene_id=scene.id, ok=False, done=index, total=total)
            continue
        asset = result["asset"]
        if result["action"] == "reused":
            if options.auto_approve and asset["status"] != "approved":
                media_service.approve(settings, project.id, asset["id"])
            note("reused", f"{scene.id}: image reused", scene_id=scene.id, done=index, total=total)
            continue
        generated += 1
        if options.auto_approve:
            media_service.approve(settings, project.id, asset["id"])
        note(
            "generated",
            f"{scene.id}: image drawn" + (" and approved" if options.auto_approve else " (needs review)"),
            scene_id=scene.id,
            done=index,
            total=total,
        )
    if failures:
        raise RuntimeError(
            "Scene images failed for: " + ", ".join(failures) + ". Resume after fixing the engine."
        )
    return generated


def _stage_clips(settings, project, options: StageOptions, note) -> int:
    document = _document(settings, project)
    total = len(document.scenes)
    generated = 0
    failures: list[str] = []
    for index, scene in enumerate(document.scenes, start=1):
        job_service.check_cancel()
        if lock_service.is_locked(settings, project.id, "clip", scene.id):
            note("skipped", f"{scene.id}: clip is locked", scene_id=scene.id, ok=False, done=index, total=total)
            continue
        image = media_service.approved_for_scene(settings, project.id, scene.id, "scene_image")
        if image is None:
            note("skipped", f"{scene.id}: approve an image first", scene_id=scene.id, ok=False, done=index, total=total)
            continue
        provider = _video_engine(settings, project, options, scene.id)
        prompt = scene_media_service.clip_prompt(scene, image)
        # One length per scene: as long as its voice, up to the engine's limit.
        duration = production_service.planned_scene_seconds(
            settings, project, document, scene, provider
        )

        def generate(scene=scene, provider=provider) -> dict:
            # Clip rendering is the slowest step: report it before the engine
            # call starts, not only when the finished clip is written.
            note("rendering", f"{scene.id}: rendering the clip…", scene_id=scene.id, done=index - 1, total=total)
            scene_media_service.run_scene_clip(
                settings, project, scene.id, provider
            )
            newest = media_service.list_assets(
                settings, project.id, asset_type="scene_clip", scene_id=scene.id
            )
            return newest[0]

        try:
            result = production_service.ensure_clip(
                settings,
                project,
                scene,
                source_image=image,
                prompt=prompt,
                action=media_service.english_only(scene.action or "").strip(),
                provider=provider,
                model="",
                duration_sec=duration,
                prompt_auto=True,
                camera=media_service.english_only(scene.camera or "").strip(),
                shot=media_service.english_only(scene.shot or "").strip(),
                generate=generate,
            )
        except Exception as exc:  # noqa: BLE001 - keep the other scenes
            failures.append(scene.id)
            note("failed", f"{scene.id}: clip failed — {str(exc)[:200]}", scene_id=scene.id, ok=False, done=index, total=total)
            continue
        asset = result["asset"]
        if options.auto_approve and asset["status"] != "approved":
            media_service.approve(settings, project.id, asset["id"])
        if result["action"] == "reused":
            note("reused", f"{scene.id}: clip reused", scene_id=scene.id, done=index, total=total)
        else:
            generated += 1
            note("generated", f"{scene.id}: clip rendered", scene_id=scene.id, done=index, total=total)
    if failures:
        raise RuntimeError(
            "Clips failed for: " + ", ".join(failures) + ". Resume to retry only those scenes."
        )
    return generated


def _stage_voice(settings, project, options: StageOptions, note) -> int:
    document = _document(settings, project)
    total = len(document.scenes)
    generated = 0
    for index, scene in enumerate(document.scenes, start=1):
        job_service.check_cancel()
        accepted = dialogue_drafts.accepted_texts(settings, project.id, scene)
        text = production_service.speech_text(scene, accepted)
        if not text:
            note("skipped", f"{scene.id}: nothing spoken", scene_id=scene.id, done=index, total=total)
            continue
        if lock_service.is_locked(settings, project.id, "narration", scene.id):
            note("skipped", f"{scene.id}: voice is locked", scene_id=scene.id, ok=False, done=index, total=total)
            continue
        approved = [
            asset
            for asset_type in ("narration", "voice_line")
            for asset in media_service.list_assets(
                settings, project.id, asset_type=asset_type, scene_id=scene.id
            )
            if asset["status"] == "approved"
        ]
        if any(
            production_service.inputs_of(asset).get("text") == text
            for asset in approved
        ):
            note("reused", f"{scene.id}: voice reused", scene_id=scene.id, done=index, total=total)
            continue
        try:
            result = narration_service.run_voice(
                settings, project, scene.id, options.voice_provider
            )
        except Exception as exc:  # noqa: BLE001 - report, keep the run resumable
            note("failed", f"{scene.id}: voice failed — {str(exc)[:200]}", scene_id=scene.id, ok=False, done=index, total=total)
            continue
        if options.auto_approve and result.get("asset_id"):
            media_service.approve(settings, project.id, result["asset_id"])
        generated += 1
        note("generated", f"{scene.id}: voice rendered", scene_id=scene.id, done=index, total=total)
    return generated


def _stage_subtitles(settings, project, options: StageOptions, note) -> int:
    document = _document(settings, project)
    durations = assembly_service.scene_durations(settings, project, document)
    total = len(document.scenes)
    generated = 0
    for index, scene in enumerate(document.scenes, start=1):
        job_service.check_cancel()
        existing = media_service.approved_for_scene(
            settings, project.id, scene.id, "subtitle"
        )
        if existing is not None:
            note("reused", f"{scene.id}: subtitles reused", scene_id=scene.id, done=index, total=total)
            continue
        duration = durations.get(scene.id, 5.0)
        text = subtitle_service.scene_srt(
            document,
            scene,
            duration,
            assembly_service.scene_line_timings(settings, project.id, scene.id, duration),
        )
        if not text.strip():
            note("skipped", f"{scene.id}: nothing to subtitle", scene_id=scene.id, done=index, total=total)
            continue
        narration_service.store_subtitles(
            settings, project, scene.id, text, provider="generated"
        )
        generated += 1
        note("generated", f"{scene.id}: subtitles written", scene_id=scene.id, done=index, total=total)
    return generated


def _stage_music(settings, project, options: StageOptions, note) -> int:
    existing = next(
        (
            asset
            for asset in media_service.list_assets(
                settings, project.id, asset_type="music"
            )
            if asset["status"] == "approved"
        ),
        None,
    )
    if existing is not None:
        note("reused", "music bed already approved")
        return 0
    if lock_service.is_locked(settings, project.id, "soundtrack", ""):
        note("skipped", "soundtrack is locked", ok=False)
        return 0
    result = narration_service.run_music(
        settings, project, provider="mock", style=project.style
    )
    if options.auto_approve and result.get("asset_id"):
        media_service.approve(settings, project.id, result["asset_id"])
    note("generated", "music bed synthesized")
    return 1


# --------------------------------------------------------------------------- #
# Run
# --------------------------------------------------------------------------- #

_STAGES: dict[str, Callable] = {
    "references": _stage_references,
    "images": _stage_images,
    "clips": _stage_clips,
    "voice": _stage_voice,
    "subtitles": _stage_subtitles,
    "music": _stage_music,
}


def run_production(
    settings: Settings,
    project: Project,
    run_id: str,
    job_id: str,
    options: StageOptions,
) -> dict:
    document = _document(settings, project)
    stages = [stage for stage in STAGES if not options.stages or stage in options.stages]
    pending_review = 0
    try:
        for stage in stages:
            job_service.check_cancel()
            production_service.update_run(settings, run_id, stage=stage)
            note = _note_factory(settings, run_id, job_id, stage)
            if stage == "validate":
                report = production_service.validate(settings, project, document)
                blocking = [check for check in report["checks"] if check["blocks_render"]]
                for warning in report["warnings"]:
                    note("warning", warning["message"], scene_id=warning.get("scene_id", ""), ok=True)
                if blocking and not options.allow_partial_export:
                    raise RuntimeError(
                        "Validation blocked the export: "
                        + "; ".join(check["message"] for check in blocking)[:800]
                    )
                note("validated", f"{len(report['warnings'])} open checks, {len(blocking)} blockers")
                continue
            if stage == "export":
                note("rendering", "assembling the final export")
                outcome = render_service.run_render(
                    settings,
                    project,
                    job_id,
                    options.transition,
                    options.transition_sec,
                    partial=bool(options.allow_partial_export),
                )
                verification = outcome.get("verification") or {}
                note(
                    "exported",
                    f"{outcome['file_path']} · {outcome.get('duration_sec')}s · "
                    + ("verified" if verification.get("ok") else "verification issues"),
                    ok=bool(verification.get("ok")),
                )
                result = {
                    "run_id": run_id,
                    "export": outcome,
                    "verification": verification,
                }
                production_service.update_run(
                    settings,
                    run_id,
                    status="completed",
                    stage="export",
                    result=result,
                    finished_at=utcnow(),
                )
                return result
            generated = _STAGES[stage](settings, project, options, note)
            pending_review += generated or 0
            if pending_review and not options.auto_approve:
                production_service.update_run(
                    settings,
                    run_id,
                    status="paused",
                    stage=stage,
                    error="Approve the generated assets, then resume production.",
                )
                return {
                    "run_id": run_id,
                    "status": "paused",
                    "stage": stage,
                    "pending_review": pending_review,
                }
        result = {"run_id": run_id, "status": "completed", "stages": stages}
        production_service.update_run(
            settings, run_id, status="completed", stage=stages[-1] if stages else "", result=result, finished_at=utcnow()
        )
        return result
    except job_service.JobCancelled:
        production_service.update_run(
            settings, run_id, status="cancelled", error="Cancelled by the user.", finished_at=utcnow()
        )
        raise
    except Exception as exc:  # noqa: BLE001 - record the exact stage and keep assets
        production_service.update_run(
            settings, run_id, status="failed", error=str(exc)[:2000], finished_at=utcnow()
        )
        raise


