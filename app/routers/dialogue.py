"""Nepali dialogue naturalizer routes.

The screenplay stays the source of truth: these routes store a *proposed*
spoken variant in `dialogue_drafts` (one row per scene line). Nothing is written
back to the story, and no audio is generated here. Every proposal is reviewed
and accepted per line before the speech stage may use it.
"""

from __future__ import annotations

import json
import uuid

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from ..config import Settings
from ..database import get_db, utcnow
from ..deps import get_settings
from ..models.project import Project, project_from_row
from ..models.story import Scene, StoryCharacter, StoryDocument
from ..services import (
    chunk_overrides,
    dialogue_chunker,
    dialogue_drafts,
    dialogue_naturalizer,
    job_service,
    media_service,
    nepali_text,
    ollama_service,
    project_settings,
    story_service,
)

router = APIRouter(prefix="/projects/{project_id}", tags=["dialogue"])

STATUSES = ("pending", "proposed", "accepted", "rejected", "stale")


class NaturalizeRequest(BaseModel):
    scene_id: str = Field(min_length=1, max_length=80)
    # Empty means every line in the scene.
    indexes: list[int] = Field(default_factory=list)
    model: str = Field(default="", max_length=120)
    temperature: float = Field(default=0.5, ge=0.0, le=1.2)


class AcceptRequest(BaseModel):
    scene_id: str = Field(min_length=1, max_length=80)
    line_index: int = Field(ge=0)
    # What the reviewer approved, including their own edits.
    text: str = Field(default="", max_length=2000)


class RejectRequest(BaseModel):
    scene_id: str = Field(min_length=1, max_length=80)
    line_index: int = Field(ge=0)


class PrepareRequest(BaseModel):
    scene_id: str = Field(min_length=1, max_length=80)
    line_index: int = Field(ge=0)
    # Empty means "the accepted spoken text, or the screenplay line".
    text: str = Field(default="", max_length=2000)
    max_chars: int = Field(default=0, ge=0, le=400)


class SettingsUpdate(BaseModel):
    pause_chunk_ms: int | None = Field(default=None, ge=0, le=2000)
    pause_line_ms: int | None = Field(default=None, ge=0, le=2000)
    chunk_chars: int | None = Field(default=None, ge=60, le=400)
    normalize_scene_audio: int | None = Field(default=None, ge=0, le=1)


class DictionaryUpdate(BaseModel):
    mapping: dict[str, str] = Field(default_factory=dict)


class ChunkTextUpdate(BaseModel):
    # `base_text` proves which prepared chunk this edit belongs to.
    text: str = Field(min_length=1, max_length=2000)
    base_text: str = Field(min_length=1, max_length=2000)


def _project(settings: Settings, project_id: str) -> Project:
    try:
        str(uuid.UUID(project_id))
    except ValueError:
        raise HTTPException(status_code=404, detail="Project not found") from None
    with get_db(settings) as conn:
        row = conn.execute("SELECT * FROM projects WHERE id = ?", (project_id,)).fetchone()
    if row is None or row["deleted_at"]:
        raise HTTPException(status_code=404, detail="Project not found")
    return project_from_row(row)


def _document(settings: Settings, project: Project) -> StoryDocument:
    document = story_service.current_document(settings, project)
    if document is None:
        raise HTTPException(status_code=409, detail="Generate a story first.")
    return document


def _scene(document: StoryDocument, scene_id: str) -> Scene:
    scene = next((item for item in document.scenes if item.id == scene_id), None)
    if scene is None:
        raise HTTPException(status_code=404, detail="Scene not found")
    return scene


def _character(document: StoryDocument, character_id: str) -> StoryCharacter | None:
    return next((item for item in document.characters if item.id == character_id), None)


def _draft_rows(settings: Settings, project_id: str) -> dict[tuple[str, int], dict]:
    with get_db(settings) as conn:
        rows = conn.execute(
            "SELECT * FROM dialogue_drafts WHERE project_id = ?", (project_id,)
        ).fetchall()
    drafts: dict[tuple[str, int], dict] = {}
    for row in rows:
        item = dict(row)
        try:
            item["flags"] = json.loads(item.get("flags") or "[]")
        except json.JSONDecodeError:
            item["flags"] = []
        drafts[(item["scene_id"], int(item["line_index"]))] = item
    return drafts


def _model_info(settings: Settings, project: Project) -> dict:
    """Installed completion models plus the model this project last wrote with."""
    info = ollama_service.status(settings)
    completion = [
        model["name"]
        for model in info.get("model_details", [])
        if "completion" in (model.get("capabilities") or [])
    ]
    names = [model["name"] for model in ollama_service.rank_models(completion)]
    with get_db(settings) as conn:
        row = conn.execute(
            "SELECT provider, model FROM story_versions WHERE project_id = ? "
            "ORDER BY version DESC LIMIT 1",
            (project.id,),
        ).fetchone()
    last_model = (row["model"] if row and row["provider"] == "ollama" else "") or ""
    default = last_model if last_model in names else (names[0] if names else last_model)
    return {
        "available": bool(info.get("available")),
        "detail": info.get("detail") or "",
        "models": names,
        "last_story_model": last_model,
        "default_model": default,
        "source": "story" if default and default == last_model else "best-installed",
    }


def _latest_line_assets(settings: Settings, project_id: str) -> dict[tuple[str, int], dict]:
    """Newest voice take per scene line, with its URL and chunk manifest."""
    assets: dict[tuple[str, int], dict] = {}
    # Newest first: the first asset seen for a line is the current take.
    for asset in media_service.list_assets(
        settings, project_id, asset_type="voice_line"
    ):
        options = asset.get("settings") or {}
        index = options.get("line_index")
        if not isinstance(index, int) or not asset.get("scene_id"):
            continue
        assets.setdefault((asset["scene_id"], index), asset)
    return assets


def _line_payload(
    scene: Scene,
    index: int,
    document: StoryDocument,
    draft: dict | None,
    asset: dict | None = None,
) -> dict:
    line = scene.dialogue[index]
    character = _character(document, line.character_id)
    # Defence in depth: even if a row was not reconciled yet, a proposal made
    # for different text is never rendered beside the new line.
    stale = bool(draft) and (draft.get("original_text") or "").strip() != (
        line.text or ""
    ).strip()
    status = "stale" if stale else ((draft or {}).get("status") or "pending")
    return {
        "scene_id": scene.id,
        "scene_title": scene.title,
        "line_index": index,
        "speaker_id": line.character_id,
        "speaker": (character.name or character.id) if character else "Narrator",
        "emotion": line.emotion or scene.emotion,
        "original": line.text,
        "status": status,
        "naturalized": "" if stale else ((draft or {}).get("naturalized_text") or ""),
        "flags": [] if stale else ((draft or {}).get("flags") or []),
        "model": (draft or {}).get("model") or "",
        "error": (draft or {}).get("error") or "",
        "updated_at": (draft or {}).get("updated_at") or "",
        "audio_url": (asset or {}).get("url") or "",
        "chunks": ((asset or {}).get("settings") or {}).get("chunks") or [],
        "chunk_pause_ms": ((asset or {}).get("settings") or {}).get("chunk_pause_ms") or 0,
    }


def _save_draft(
    settings: Settings,
    project_id: str,
    scene_id: str,
    line_index: int,
    *,
    original: str,
    text: str,
    status: str,
    flags: list[dict],
    emotion: str,
    model: str,
    error: str = "",
) -> None:
    now = utcnow()
    with get_db(settings) as conn:
        conn.execute(
            """
            INSERT INTO dialogue_drafts (
                project_id, scene_id, line_index, original_text, naturalized_text,
                status, flags, emotion, provider, model, error, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'ollama', ?, ?, ?, ?)
            ON CONFLICT (project_id, scene_id, line_index) DO UPDATE SET
                original_text = excluded.original_text,
                naturalized_text = excluded.naturalized_text,
                status = excluded.status,
                flags = excluded.flags,
                emotion = excluded.emotion,
                model = excluded.model,
                error = excluded.error,
                updated_at = excluded.updated_at
            """,
            (
                project_id,
                scene_id,
                line_index,
                original,
                text,
                status,
                json.dumps(flags, ensure_ascii=False),
                emotion,
                model,
                error,
                now,
                now,
            ),
        )


def _save_error(
    settings: Settings,
    project_id: str,
    scene_id: str,
    line_index: int,
    original: str,
    message: str,
) -> None:
    """Record a per-line failure without touching a proposal already reviewed."""
    now = utcnow()
    with get_db(settings) as conn:
        conn.execute(
            """
            INSERT INTO dialogue_drafts (
                project_id, scene_id, line_index, original_text, status, error,
                created_at, updated_at
            ) VALUES (?, ?, ?, ?, 'pending', ?, ?, ?)
            ON CONFLICT (project_id, scene_id, line_index) DO UPDATE SET
                original_text = excluded.original_text,
                error = excluded.error,
                updated_at = excluded.updated_at
            """,
            (project_id, scene_id, line_index, original, message[:600], now, now),
        )


def _context(scene: Scene, character: StoryCharacter | None, line_emotion: str) -> dict:
    scene_bits = [scene.title, scene.location, scene.time, scene.action]
    context = " · ".join(bit for bit in scene_bits if bit)
    return {
        "scene": context,
        "speaker": (character.name if character else "") or "",
        "personality": (character.personality if character else "") or "",
        "relationships": (character.relationships if character else "") or "",
        "speech_style": (character.speech_style if character else "") or "",
        "emotion": line_emotion or scene.emotion,
    }


@router.get("/dialogue")
def dialogue_board(
    project_id: str,
    settings: Settings = Depends(get_settings),
) -> dict:
    """Every dialogue line with its original text and any spoken draft."""
    project = _project(settings, project_id)
    document = story_service.current_document(settings, project)
    # Old proposals must never sit beside a line that has since changed.
    dialogue_drafts.reconcile(settings, project.id, document)
    models = _model_info(settings, project)
    drafts = _draft_rows(settings, project.id)
    assets = _latest_line_assets(settings, project.id)
    lines: list[dict] = []
    if document is not None:
        for scene in document.scenes:
            for index in range(len(scene.dialogue)):
                key = (scene.id, index)
                lines.append(
                    _line_payload(
                        scene, index, document, drafts.get(key), assets.get(key)
                    )
                )
    return {
        "models": models,
        "settings": project_settings.values(settings, project.id),
        "lines": lines,
    }


@router.post(
    "/dialogue/naturalize", status_code=status.HTTP_202_ACCEPTED
)
def naturalize_lines(
    project_id: str,
    payload: NaturalizeRequest,
    settings: Settings = Depends(get_settings),
) -> dict:
    """Propose spoken Nepali for one line or the whole scene, as a job."""
    project = _project(settings, project_id)
    document = _document(settings, project)
    dialogue_drafts.reconcile(settings, project.id, document)
    scene = _scene(document, payload.scene_id)
    indexes = list(dict.fromkeys(payload.indexes)) or list(range(len(scene.dialogue)))
    if not scene.dialogue:
        raise HTTPException(status_code=409, detail="This scene has no dialogue.")
    if any(index < 0 or index >= len(scene.dialogue) for index in indexes):
        raise HTTPException(status_code=422, detail="A line index is out of range.")
    info = _model_info(settings, project)
    if not info["available"]:
        raise HTTPException(
            status_code=409,
            detail=(
                "Ollama is not reachable, so the naturalizer cannot run. "
                "Start Ollama and try again. The screenplay was not changed."
            ),
        )
    model = (payload.model or info["default_model"] or "").strip()
    if not model:
        raise HTTPException(status_code=409, detail="No local text model is installed.")

    job_id = job_service.create_job(
        settings,
        project.id,
        "dialogue_naturalize",
        f"Naturalize {len(indexes)} line(s) in {scene.id}",
    )
    job_service.run_async(
        settings,
        job_id,
        lambda: _run_naturalize(
            settings, project, scene.id, indexes, model, payload.temperature
        ),
    )
    return {"job_id": job_id, "status": "queued", "model": model}


def _run_naturalize(
    settings: Settings,
    project: Project,
    scene_id: str,
    indexes: list[int],
    model: str,
    temperature: float,
) -> dict:
    document = story_service.current_document(settings, project)
    if document is None:
        raise dialogue_naturalizer.NaturalizerError("Generate a story first.")
    scene = _scene(document, scene_id)
    dialogue_drafts.reconcile(settings, project.id, document)
    done = 0
    failed = 0
    for position, index in enumerate(indexes, start=1):
        job_service.check_cancel()
        line = scene.dialogue[index]
        original = (line.text or "").strip()
        if not original:
            failed += 1
            _save_error(settings, project.id, scene.id, index, original, "This line is empty.")
            continue
        character = _character(document, line.character_id)
        context = _context(scene, character, line.emotion)
        try:
            result = dialogue_naturalizer.naturalize(
                settings,
                model,
                original,
                temperature=temperature,
                **context,
            )
        except dialogue_naturalizer.NaturalizerError as exc:
            failed += 1
            _save_error(settings, project.id, scene.id, index, original, str(exc))
        else:
            _save_draft(
                settings,
                project.id,
                scene.id,
                index,
                original=original,
                text=result["dialogue"],
                status="proposed",
                flags=result["flags"],
                emotion=context["emotion"],
                model=model,
            )
            done += 1
        job_service.set_progress(
            settings,
            f"Line {position}/{len(indexes)} · {scene.id}",
            position,
            len(indexes),
        )
    if done == 0 and failed:
        raise dialogue_naturalizer.NaturalizerError(
            "The naturalizer produced no usable line. See the per-line errors."
        )
    return {"scene_id": scene.id, "naturalized": done, "failed": failed, "model": model}


@router.post("/dialogue/accept")
def accept_naturalized(
    project_id: str,
    payload: AcceptRequest,
    settings: Settings = Depends(get_settings),
) -> dict:
    """Store the reviewer-approved spoken text for one line.

    The original dialogue in the story is not modified. Text is taken exactly as
    the reviewer approved it (including their own edits); anything unusual is
    reported as a flag, never silently corrected.
    """
    project = _project(settings, project_id)
    document = _document(settings, project)
    dialogue_drafts.reconcile(settings, project.id, document)
    scene = _scene(document, payload.scene_id)
    if payload.line_index >= len(scene.dialogue):
        raise HTTPException(status_code=422, detail="Line index is out of range.")
    line = scene.dialogue[payload.line_index]
    text = dialogue_naturalizer.clean_dialogue(payload.text)
    if not text:
        raise HTTPException(status_code=422, detail="There is no text to accept.")
    flags = dialogue_naturalizer.assess(text, line.text or "")
    _save_draft(
        settings,
        project.id,
        scene.id,
        payload.line_index,
        original=line.text or "",
        text=text,
        status="accepted",
        flags=flags,
        emotion=line.emotion or scene.emotion,
        model="",
    )
    drafts = _draft_rows(settings, project.id)
    draft = drafts.get((scene.id, payload.line_index))
    return {"line": _line_payload(scene, payload.line_index, document, draft)}


@router.post("/dialogue/reject")
def reject_naturalized(
    project_id: str,
    payload: RejectRequest,
    settings: Settings = Depends(get_settings),
) -> dict:
    """Keep the original line; the proposal stays visible but is not approved."""
    project = _project(settings, project_id)
    document = _document(settings, project)
    dialogue_drafts.reconcile(settings, project.id, document)
    scene = _scene(document, payload.scene_id)
    if payload.line_index >= len(scene.dialogue):
        raise HTTPException(status_code=422, detail="Line index is out of range.")
    drafts = _draft_rows(settings, project.id)
    draft = drafts.get((scene.id, payload.line_index))
    if draft is None:
        raise HTTPException(status_code=404, detail="That line has no proposal yet.")
    now = utcnow()
    with get_db(settings) as conn:
        conn.execute(
            "UPDATE dialogue_drafts SET status = 'rejected', updated_at = ? "
            "WHERE project_id = ? AND scene_id = ? AND line_index = ?",
            (now, project.id, scene.id, payload.line_index),
        )
    drafts = _draft_rows(settings, project.id)
    draft = drafts.get((scene.id, payload.line_index))
    return {"line": _line_payload(scene, payload.line_index, document, draft)}


@router.get("/dialogue/settings")
def get_speech_settings(
    project_id: str, settings: Settings = Depends(get_settings)
) -> dict:
    project = _project(settings, project_id)
    return project_settings.values(settings, project.id)


@router.put("/dialogue/settings")
def save_speech_settings(
    project_id: str,
    payload: SettingsUpdate,
    settings: Settings = Depends(get_settings),
) -> dict:
    project = _project(settings, project_id)
    updates = {
        key: value
        for key, value in payload.model_dump().items()
        if value is not None
    }
    return project_settings.set_many(settings, project.id, updates)


@router.get("/dialogue/pronunciation")
def get_pronunciation(
    project_id: str, settings: Settings = Depends(get_settings)
) -> dict:
    project = _project(settings, project_id)
    return {"mapping": nepali_text.load_dictionary(settings, project)}


@router.put("/dialogue/pronunciation")
def save_pronunciation(
    project_id: str,
    payload: DictionaryUpdate,
    settings: Settings = Depends(get_settings),
) -> dict:
    project = _project(settings, project_id)
    if len(payload.mapping) > 200:
        raise HTTPException(status_code=422, detail="Keep the dictionary under 200 entries.")
    mapping = nepali_text.save_dictionary(settings, project, payload.mapping)
    return {"mapping": mapping}


def _preparation(
    settings: Settings,
    project: Project,
    scene: Scene,
    line_index: int,
    text: str = "",
    max_chars: int = 0,
) -> dict:
    """Prepare one line and its chunks, with saved chunk edits applied."""
    line = scene.dialogue[line_index]
    drafts = _draft_rows(settings, project.id)
    draft = drafts.get((scene.id, line_index)) or {}
    source = text.strip() or (
        (draft.get("naturalized_text") or "").strip()
        if draft.get("status") == "accepted"
        else ""
    ) or line.text
    normalized = nepali_text.normalize(source)
    dictionary = nepali_text.load_dictionary(settings, project)
    prepared = nepali_text.apply_dictionary(normalized, dictionary)
    chunk_chars = max_chars or project_settings.get_int(
        settings, project.id, "chunk_chars"
    )
    chunks = chunk_overrides.apply(
        dialogue_chunker.chunk(prepared, max_chars=chunk_chars),
        chunk_overrides.for_line(settings, project.id, scene.id, line_index),
    )
    return {
        "source": source,
        "normalized": normalized,
        "prepared": prepared,
        "dictionary": dictionary,
        "replacements": nepali_text.find_replacements(prepared),
        "chunks": chunks,
        "chunk_chars": chunk_chars,
        "pause_ms": project_settings.get_int(settings, project.id, "pause_chunk_ms"),
    }


@router.post("/dialogue/prepare")
def prepare_line(
    project_id: str,
    payload: PrepareRequest,
    settings: Settings = Depends(get_settings),
) -> dict:
    """Normalize, apply approved pronunciations and preview TTS chunks.

    Read-only: nothing is stored, so a reviewer can look at the prepared text
    and the chunk split before any audio is generated.
    """
    project = _project(settings, project_id)
    document = _document(settings, project)
    scene = _scene(document, payload.scene_id)
    if payload.line_index >= len(scene.dialogue):
        raise HTTPException(status_code=422, detail="Line index is out of range.")
    return _preparation(
        settings, project, scene, payload.line_index, payload.text, payload.max_chars
    )


@router.put("/dialogue/{scene_id}/lines/{line_index}/chunks/{chunk_index}")
def save_chunk_text(
    project_id: str,
    scene_id: str,
    line_index: int,
    chunk_index: int,
    payload: ChunkTextUpdate,
    settings: Settings = Depends(get_settings),
) -> dict:
    """Edit the text spoken for one chunk, without touching the approved line."""
    project = _project(settings, project_id)
    document = _document(settings, project)
    scene = _scene(document, scene_id)
    if line_index >= len(scene.dialogue):
        raise HTTPException(status_code=422, detail="Line index is out of range.")
    chunks = _preparation(settings, project, scene, line_index)["chunks"]
    if chunk_index < 0 or chunk_index >= len(chunks):
        raise HTTPException(status_code=404, detail="That chunk does not exist.")
    chunk = chunks[chunk_index]
    base = (chunk.get("base_text") or chunk.get("text") or "").strip()
    if base != payload.base_text.strip():
        raise HTTPException(
            status_code=409,
            detail="This chunk changed since it was prepared. Prepare the line again.",
        )
    text = payload.text.strip()
    if not text:
        raise HTTPException(status_code=422, detail="There is no text to save.")
    saved = chunk_overrides.set_text(
        settings, project.id, scene.id, line_index, chunk_index, base, text
    )
    return {"chunk": saved, "chunks": _preparation(settings, project, scene, line_index)["chunks"]}


@router.delete("/dialogue/{scene_id}/lines/{line_index}/chunks/{chunk_index}")
def reset_chunk_text(
    project_id: str,
    scene_id: str,
    line_index: int,
    chunk_index: int,
    settings: Settings = Depends(get_settings),
) -> dict:
    project = _project(settings, project_id)
    chunk_overrides.clear(settings, project.id, scene_id, line_index, chunk_index)
    return {"removed": True}


@router.get("/dialogue/{scene_id}/lines/{line_index}/chunks/{chunk_index}/audio")
def chunk_audio(
    project_id: str,
    scene_id: str,
    line_index: int,
    chunk_index: int,
    settings: Settings = Depends(get_settings),
) -> FileResponse:
    """Serve one cached chunk clip for review."""
    project = _project(settings, project_id)
    assets = _latest_line_assets(settings, project.id)
    asset = assets.get((scene_id, line_index))
    if asset is None:
        raise HTTPException(status_code=404, detail="That line has no take yet.")
    chunks = (asset.get("settings") or {}).get("chunks") or []
    if chunk_index < 0 or chunk_index >= len(chunks):
        raise HTTPException(status_code=404, detail="That chunk does not exist.")
    root = media_service.project_root(settings, project).resolve()
    path = (root / str(chunks[chunk_index].get("path") or "")).resolve()
    if root not in path.parents or not path.exists():
        raise HTTPException(status_code=404, detail="The chunk audio file is missing.")
    return FileResponse(path, media_type="audio/wav", filename=path.name)
