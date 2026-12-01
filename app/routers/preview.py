"""Per-scene preview before the final render.

One scene's picture, its speech, the scene effect, an optional music bed and the
subtitle cues, so timing and lip sync can be checked (and fixed) before the
whole film is assembled. The preview is a normal media asset, cached by the
exact takes and options that produced it.
"""

from __future__ import annotations

import hashlib
import json

from fastapi import APIRouter, Depends, HTTPException, Response, status
from pydantic import BaseModel, Field

from ..config import Settings
from ..deps import get_settings
from ..models.project import Project
from ..models.story import Scene, StoryDocument
from ..services import (
    assembly_service,
    dialogue_drafts,
    job_service,
    media_service,
    project_settings,
    project_store,
    story_service,
    subtitle_service,
)

router = APIRouter(prefix="/projects/{project_id}", tags=["preview"])

VOICES = ("dialogue", "narration", "none")


class PreviewRequest(BaseModel):
    # dialogue = the approved line takes, narration = whole-scene narration.
    voice: str = Field(default="dialogue", max_length=20)
    sfx: bool = True
    music: bool = False


def _project(settings: Settings, project_id: str) -> Project:
    try:
        return project_store.fetch_project(settings, project_id)
    except project_store.ProjectNotFound:
        raise HTTPException(status_code=404, detail="Project not found") from None


def _document(settings: Settings, project: Project) -> StoryDocument:
    document = story_service.current_document(settings, project)
    if document is None:
        raise HTTPException(status_code=409, detail="Generate a story first.")
    return document


def _scene(document: StoryDocument, scene_id: str) -> Scene:
    scene = next((item for item in document.scenes if item.id == scene_id), None)
    if scene is None:
        raise HTTPException(status_code=404, detail=f"Scene {scene_id} is not in the story.")
    return scene


def _asset_summary(asset: dict | None, **extra) -> dict | None:
    if asset is None:
        return None
    options = asset.get("settings") or {}
    summary = {
        "asset_id": asset["id"],
        "url": asset["url"],
        "duration_sec": asset["duration_sec"],
        "status": asset["status"],
        "provider": asset["provider"],
    }
    summary.update(extra)
    if "kind" in options:
        summary["kind"] = options["kind"]
    return summary


def _options(voice: str, sfx: bool, music: bool) -> dict:
    return {"voice": voice, "sfx": bool(sfx), "music": bool(music)}


def _preview_key(
    settings: Settings,
    project: Project,
    scene: Scene,
    options: dict,
) -> str:
    """Fingerprint of everything the preview shows: takes, timings, options."""
    lines = []
    for asset in assembly_service.voice_lines_for_scene(settings, project.id, scene.id):
        line_settings = asset.get("settings") or {}
        lines.append(
            {
                "id": asset["id"],
                "offset": round(float(line_settings.get("offset") or 0.0), 3),
                "trim_start": round(float(line_settings.get("trim_start") or 0.0), 3),
                "trim_end": round(float(line_settings.get("trim_end") or 0.0), 3),
            }
        )
    clip = media_service.approved_for_scene(settings, project.id, scene.id, "scene_clip")
    lipsync = media_service.approved_for_scene(
        settings, project.id, scene.id, "scene_lipsync"
    )
    narration = media_service.approved_for_scene(
        settings, project.id, scene.id, "narration"
    )
    sfx = media_service.approved_for_scene(settings, project.id, scene.id, "sfx")
    music = assembly_service.approved_music(settings, project)
    payload = {
        "aspect": project.aspect_ratio,
        "options": options,
        "clip": clip["id"] if clip else "",
        "lipsync": lipsync["id"] if lipsync else "",
        "lines": lines,
        "narration": narration["id"] if narration else "",
        "sfx": sfx["id"] if sfx and options.get("sfx") else "",
        "music": music["id"] if music and options.get("music") else "",
        "pause_line_ms": project_settings.get_int(settings, project.id, "pause_line_ms"),
    }
    blob = json.dumps(payload, sort_keys=True)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:12]


def _cues(
    settings: Settings,
    project: Project,
    document: StoryDocument,
    scene: Scene,
    duration: float,
    timings: dict[int, tuple[float, float]],
    accepted: dict[int, str],
) -> list[dict]:
    """Hand-edited subtitles win; otherwise rebuild them from the line takes."""
    subtitles = media_service.approved_for_scene(
        settings, project.id, scene.id, "subtitle"
    )
    if subtitles is not None and subtitles["provider"] == "user":
        path = media_service.absolute_path(settings, project, subtitles["file_path"])
        if path.is_file():
            cues = subtitle_service.parse_srt(path.read_text(encoding="utf-8"))
            if cues:
                return cues
    return [
        {"start": round(start, 3), "end": round(end, 3), "text": text}
        for start, end, text in subtitle_service.timed_cues(
            scene, document, 0.0, duration, timings, accepted
        )
    ]


def _payload(
    settings: Settings, project: Project, document: StoryDocument, scene: Scene
) -> dict:
    durations = assembly_service.scene_durations(settings, project, document)
    duration = float(durations.get(scene.id) or 0.0)
    timings = assembly_service.scene_line_timings(
        settings, project.id, scene.id, duration
    )
    accepted = dialogue_drafts.accepted_texts(settings, project.id, scene)
    names = {character.id: character.name for character in document.characters}
    assets = {
        int((asset.get("settings") or {}).get("line_index", -1)): asset
        for asset in assembly_service.voice_lines_for_scene(
            settings, project.id, scene.id
        )
    }

    lines = []
    for index, line in enumerate(scene.dialogue):
        asset = assets.get(index)
        offset, length = timings.get(index, (0.0, 0.0))
        line_settings = (asset or {}).get("settings") or {}
        lines.append(
            {
                "index": index,
                "character": names.get(line.character_id, "") or "Narrator",
                "character_id": line.character_id,
                "text": accepted.get(index) or line.text,
                "screenplay": line.text,
                "approved": asset is not None,
                "asset_id": asset["id"] if asset else "",
                "url": asset["url"] if asset else "",
                "offset": round(float(offset), 3),
                "length": round(float(length), 3),
                "duration_sec": float((asset or {}).get("duration_sec") or 0.0),
                "trim_start": round(float(line_settings.get("trim_start") or 0.0), 3),
                "trim_end": round(float(line_settings.get("trim_end") or 0.0), 3),
            }
        )

    clip = media_service.approved_for_scene(settings, project.id, scene.id, "scene_clip")
    lipsync = media_service.approved_for_scene(
        settings, project.id, scene.id, "scene_lipsync"
    )
    source = lipsync or clip
    narration = media_service.approved_for_scene(
        settings, project.id, scene.id, "narration"
    )
    sfx = media_service.approved_for_scene(settings, project.id, scene.id, "sfx")
    music = assembly_service.approved_music(settings, project)
    preview = media_service.approved_for_scene(
        settings, project.id, scene.id, "scene_preview"
    )
    current_options = (preview or {}).get("settings", {}).get("options") or {
        "voice": "dialogue",
        "sfx": True,
        "music": False,
    }
    stale = bool(
        preview
        and (preview.get("settings") or {}).get("preview_key")
        != _preview_key(settings, project, scene, current_options)
    )

    return {
        "scene": {
            "id": scene.id,
            "title": scene.title,
            "order": [item.id for item in document.scenes].index(scene.id) + 1,
            "duration": round(duration, 3),
            "speaks_on_screen": scene.speaks_on_screen,
        },
        "clip": _asset_summary(clip),
        "lipsync": _asset_summary(lipsync),
        "source": _asset_summary(source, lip_synced=bool(lipsync)),
        "preview": (
            None
            if preview is None
            else {
                **_asset_summary(preview),
                "options": current_options,
                "key": (preview.get("settings") or {}).get("preview_key", ""),
                "stale": stale,
            }
        ),
        "options": current_options,
        "cues": _cues(
            settings, project, document, scene, duration, timings, accepted
        ),
        "lines": lines,
        "narration": _asset_summary(narration),
        "sfx": _asset_summary(sfx),
        "music": _asset_summary(
            music,
            style=(music or {}).get("settings", {}).get("style") or "",
            prompt=(music or {}).get("prompt") or "",
        ),
        "voices": list(VOICES),
    }


@router.get("/scenes/{scene_id}/preview")
def get_scene_preview(
    project_id: str,
    scene_id: str,
    settings: Settings = Depends(get_settings),
) -> dict:
    """Everything the preview page needs for one scene."""
    project = _project(settings, project_id)
    document = _document(settings, project)
    return _payload(settings, project, document, _scene(document, scene_id))


@router.post("/scenes/{scene_id}/preview", status_code=status.HTTP_202_ACCEPTED)
def build_scene_preview(
    project_id: str,
    scene_id: str,
    response: Response,
    payload: PreviewRequest | None = None,
    settings: Settings = Depends(get_settings),
) -> dict:
    """Render the scene preview, or reuse the one matching the same inputs."""
    request = payload or PreviewRequest()
    voice = request.voice.strip().lower()
    if voice not in VOICES:
        raise HTTPException(status_code=422, detail="Pick dialogue, narration or none.")
    project = _project(settings, project_id)
    document = _document(settings, project)
    scene = _scene(document, scene_id)
    if assembly_service.effective_clip(settings, project.id, scene.id) is None:
        raise HTTPException(
            status_code=409,
            detail="Approve a clip for this scene before previewing it.",
        )
    options = _options(voice, request.sfx, request.music)
    key = _preview_key(settings, project, scene, options)

    current = media_service.approved_for_scene(
        settings, project.id, scene.id, "scene_preview"
    )
    if current is not None:
        root = media_service.project_root(settings, project)
        if (
            (current.get("settings") or {}).get("preview_key") == key
            and (root / current["file_path"]).exists()
        ):
            response.status_code = status.HTTP_200_OK
            return {
                "reused": True,
                "asset_id": current["id"],
                "url": current["url"],
                "duration_sec": current["duration_sec"],
                "key": key,
            }

    job_id = job_service.create_job(
        settings, project.id, "scene_preview", f"Preview {scene.id}"
    )
    job_service.run_async(
        settings,
        job_id,
        lambda: _run_preview(settings, project, scene_id, options, key),
    )
    return {"job_id": job_id, "status": "queued", "key": key, "options": options}


def _run_preview(
    settings: Settings, project: Project, scene_id: str, options: dict, key: str
) -> dict:
    document = story_service.current_document(settings, project)
    if document is None:
        raise media_service.MediaError("Generate a story first.")
    scene = _scene(document, scene_id)
    directory = media_service.scene_dir(settings, project, scene.id)
    out_path = directory / f"preview-{key}.mp4"
    duration = assembly_service.render_scene_preview(
        settings,
        project,
        scene,
        out_path,
        voice=options["voice"],
        sfx=bool(options["sfx"]),
        music=bool(options["music"]),
    )
    asset = media_service.register(
        settings,
        project,
        asset_type="scene_preview",
        file_path=media_service.relative_path(settings, project, out_path),
        provider="ffmpeg",
        model="h264/aac",
        prompt=scene.title or scene.id,
        status="ready",
        scene_id=scene.id,
        duration_sec=duration,
        options={"preview_key": key, "options": options},
    )
    for old in media_service.list_assets(
        settings, project.id, asset_type="scene_preview", scene_id=scene.id
    ):
        if old["id"] == asset["id"] or old["status"] != "approved":
            continue
        media_service.set_status(settings, project.id, old["id"], "ready")
    return media_service.set_status(settings, project.id, asset["id"], "approved")
