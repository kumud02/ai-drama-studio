"""Media assets: images, clips, audio, subtitles, exports.

Files live inside the project folder; SQLite only stores metadata and paths
relative to that folder. Every path is resolved and checked to stay inside it.
"""

from __future__ import annotations

import json
import re
import uuid
from pathlib import Path

from ..config import Settings
from ..database import get_db, utcnow
from ..models.project import STAGES, Project
from ..models.story import Scene, StoryCharacter, StoryDocument
from . import storage

ASSET_TYPES = {
    "scene_image",
    "concept_image",
    "scene_clip",
    "scene_lipsync",
    "scene_preview",
    "character_reference",
    "character_prompt",
    "voice_line",
    "scene_audio",
    "narration",
    "music",
    "sfx",
    "subtitle",
    "export",
}


class MediaError(RuntimeError):
    """A media operation could not be completed."""


def project_root(settings: Settings, project: Project) -> Path:
    return storage.project_path(settings, project.dir_name)


def absolute_path(settings: Settings, project: Project, rel_path: str) -> Path:
    """Resolve a stored relative path, refusing anything outside the project."""
    root = project_root(settings, project).resolve()
    candidate = (root / rel_path).resolve()
    if candidate != root and root not in candidate.parents:
        raise MediaError("Refusing to use a path outside the project folder.")
    return candidate


def relative_path(settings: Settings, project: Project, path: Path) -> str:
    root = project_root(settings, project).resolve()
    resolved = path.resolve()
    if root not in resolved.parents:
        raise MediaError("Refusing to store a path outside the project folder.")
    return resolved.relative_to(root).as_posix()


def register(
    settings: Settings,
    project: Project,
    *,
    asset_type: str,
    file_path: str,
    provider: str,
    model: str = "",
    prompt: str = "",
    options: dict | None = None,
    status: str = "ready",
    scene_id: str | None = None,
    character_id: str | None = None,
    width: int | None = None,
    height: int | None = None,
    duration_sec: float | None = None,
) -> dict:
    if asset_type not in ASSET_TYPES:
        raise MediaError(f"Unknown asset type: {asset_type}")
    asset_id = str(uuid.uuid4())
    now = utcnow()
    with get_db(settings) as conn:
        conn.execute(
            """
            INSERT INTO media_assets
                (id, project_id, scene_id, character_id, asset_type, file_path,
                 provider, model, prompt, settings, status, error, width, height,
                 duration_sec, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '', ?, ?, ?, ?, ?)
            """,
            (
                asset_id,
                project.id,
                scene_id,
                character_id,
                asset_type,
                file_path,
                provider,
                model,
                prompt,
                json.dumps(options or {}),
                status,
                width,
                height,
                duration_sec,
                now,
                now,
            ),
        )
    asset = get_asset(settings, project.id, asset_id)
    assert asset is not None
    return asset


def get_asset(settings: Settings, project_id: str, asset_id: str) -> dict | None:
    with get_db(settings) as conn:
        row = conn.execute(
            "SELECT * FROM media_assets WHERE id = ? AND project_id = ?",
            (asset_id, project_id),
        ).fetchone()
    return _row_to_asset(row) if row else None


def list_assets(
    settings: Settings,
    project_id: str,
    asset_type: str | None = None,
    scene_id: str | None = None,
) -> list[dict]:
    query = "SELECT * FROM media_assets WHERE project_id = ?"
    params: list = [project_id]
    if asset_type:
        query += " AND asset_type = ?"
        params.append(asset_type)
    if scene_id:
        query += " AND scene_id = ?"
        params.append(scene_id)
    query += " ORDER BY created_at DESC, rowid DESC"
    with get_db(settings) as conn:
        rows = conn.execute(query, params).fetchall()
    return [_row_to_asset(row) for row in rows]


def _row_to_asset(row) -> dict:
    asset = dict(row)
    asset["settings"] = json.loads(asset.get("settings") or "{}")
    asset["url"] = f"/media/{asset['project_id']}/{asset['file_path']}"
    return asset


def approve(settings: Settings, project_id: str, asset_id: str) -> dict:
    """Approve one asset; siblings of the same scene/type become 'ready' again."""
    asset = get_asset(settings, project_id, asset_id)
    if asset is None:
        raise MediaError("Asset not found.")
    now = utcnow()
    with get_db(settings) as conn:
        conn.execute(
            "UPDATE media_assets SET status = 'ready', updated_at = ? "
            "WHERE project_id = ? AND asset_type = ? AND status = 'approved' "
            "AND COALESCE(scene_id, '') = COALESCE(?, '') AND COALESCE(character_id, '') = COALESCE(?, '')",
            (now, project_id, asset["asset_type"], asset["scene_id"], asset["character_id"]),
        )
        conn.execute(
            "UPDATE media_assets SET status = 'approved', updated_at = ? WHERE id = ?",
            (now, asset_id),
        )
    approved = get_asset(settings, project_id, asset_id)
    assert approved is not None
    return approved


def update_options(
    settings: Settings, project_id: str, asset_id: str, options: dict
) -> dict:
    """Merge new options into an asset's settings JSON."""
    asset = get_asset(settings, project_id, asset_id)
    if asset is None:
        raise MediaError("Asset not found.")
    merged = {**asset["settings"], **options}
    with get_db(settings) as conn:
        conn.execute(
            "UPDATE media_assets SET settings = ?, updated_at = ? WHERE id = ? AND project_id = ?",
            (json.dumps(merged), utcnow(), asset_id, project_id),
        )
    updated = get_asset(settings, project_id, asset_id)
    assert updated is not None
    return updated


def set_status(settings: Settings, project_id: str, asset_id: str, status: str) -> dict:
    if status not in {"ready", "approved", "rejected", "stale", "failed"}:
        raise MediaError(f"Unknown status: {status}")
    with get_db(settings) as conn:
        conn.execute(
            "UPDATE media_assets SET status = ?, updated_at = ? WHERE id = ? AND project_id = ?",
            (status, utcnow(), asset_id, project_id),
        )
    asset = get_asset(settings, project_id, asset_id)
    if asset is None:
        raise MediaError("Asset not found.")
    return asset


def delete(settings: Settings, project: Project, asset_id: str) -> None:
    asset = get_asset(settings, project.id, asset_id)
    if asset is None:
        raise MediaError("Asset not found.")
    sidecar_path: str | None = None
    try:
        path = absolute_path(settings, project, asset["file_path"])
        if path.is_file():
            path.unlink()
        if asset["asset_type"] == "export":
            sidecar = path.with_suffix(".srt")
            if sidecar.is_file():
                sidecar.unlink()
            # The export's subtitles are registered as their own 'subtitle'
            # asset; dropping only the MP4 would leave that row pointing at a
            # file that no longer exists (and count as approved subtitles).
            sidecar_path = relative_path(settings, project, sidecar)
    except MediaError:
        pass  # metadata still goes away even if the file is already missing
    with get_db(settings) as conn:
        if sidecar_path:
            conn.execute(
                "DELETE FROM media_assets WHERE project_id = ? "
                "AND asset_type = 'subtitle' AND file_path = ?",
                (project.id, sidecar_path),
            )
        conn.execute("DELETE FROM media_assets WHERE id = ? AND project_id = ?", (asset_id, project.id))


def approved_for_scene(
    settings: Settings, project_id: str, scene_id: str, asset_type: str
) -> dict | None:
    with get_db(settings) as conn:
        row = conn.execute(
            "SELECT * FROM media_assets WHERE project_id = ? AND scene_id = ? "
            "AND asset_type = ? AND status = 'approved' ORDER BY updated_at DESC LIMIT 1",
            (project_id, scene_id, asset_type),
        ).fetchone()
    return _row_to_asset(row) if row else None


# --------------------------------------------------------------------------- #
# Prompts
# --------------------------------------------------------------------------- #

# Real data carries both spellings: "character-1" from the generator and
# "Character-2" from prompts typed by hand, so the match ignores case.
_INTERNAL_REF = re.compile(r"\s*\((?:character|scene)-\d+\)", re.IGNORECASE)
_INTERNAL_ID = re.compile(r"\b(?:character|scene)-\d+\b", re.IGNORECASE)


def clean_prompt(text: str) -> str:
    """Remove internal ids like character-1 that models would render literally."""
    text = _INTERNAL_REF.sub("", text)
    text = _INTERNAL_ID.sub("", text)
    return re.sub(r"\s{2,}", " ", text).replace(" .", ".").strip()


# Video engines take a bounded prompt; anything longer is silently dropped.
PROMPT_LIMIT = 900

_SENTENCE_END = (". ", "! ", "? ")
_CLAUSE_END = ("; ", ", ")


def truncate_prompt(text: str, limit: int = PROMPT_LIMIT) -> str:
    """Shorten a prompt without cutting a word (or a clause) in half.

    A hard slice ends mid-sentence ("Aspect ratio 9:1"), which the model reads
    as noise. The longest complete sentence inside the budget wins, then a
    clause, then a whole word; the result still ends like a sentence.
    """
    text = (text or "").strip()
    if len(text) <= limit:
        return text
    window = text[:limit]
    for separators, keeps_mark in ((_SENTENCE_END, True), (_CLAUSE_END, False)):
        cut = max(window.rfind(separator) for separator in separators)
        if cut >= limit // 2:
            return _end_sentence(window[: cut + 1] if keeps_mark else window[:cut])
    space = window.rfind(" ")
    return _end_sentence(window[:space] if space > 0 else window)


def _end_sentence(text: str) -> str:
    base = text.rstrip(" ,;:-")
    if not base:
        return ""
    return base if base.endswith((".", "!", "?")) else base + "."


_NON_LATIN = re.compile(r"[\u0900-\u097F\u0600-\u06FF\u4E00-\u9FFF]+")


def english_only(text: str) -> str:
    """Drop words an English image encoder cannot read.

    Devanagari (and other non-Latin) tokens are noise to CLIP: they eat the
    token budget and steer every render toward the same generic image, so the
    prompts sent to image models keep only what the model can decode.
    """
    if not text:
        return ""
    cleaned = _NON_LATIN.sub(" ", text)
    cleaned = re.sub(r"\s{2,}", " ", cleaned).strip(" .,;:")
    return cleaned if re.search(r"[A-Za-z]{2}", cleaned) else ""


# Words that turn a style name into what an image model actually needs to hear.
# "cinematic 3D render" alone is read as "cinematic", so the render language is
# spelled out whenever the style asks for it.
STYLE_RENDER_HINTS = {
    "3d": (
        "3D render, photorealistic CGI, physically based materials and lighting, "
        "subsurface scattering in skin, ray-traced shadows, volumetric light, "
        "shallow depth of field, high polygon detail"
    ),
    "2d": (
        "flat 2D animation, hand-drawn cel shading, bold clean outlines, "
        "painted backgrounds, limited colour palette"
    ),
    "realistic": (
        "photorealistic photograph, natural skin texture, real lens, subtle film "
        "grain, practical lighting"
    ),
    "anime": "cel-shaded anime key visual, clean linework, flat colour blocking",
    "watercolor": "watercolour on paper, soft pigment washes, visible paper grain",
    "painting": (
        "oil painting on canvas, visible brush strokes, painterly texture, "
        "impasto highlights, canvas grain"
    ),
    "comic": "comic book illustration, inked linework, halftone shading, graphic novel panel art",
}


def style_render_hint(style: str) -> str:
    text = (style or "").lower()
    seen: list[str] = []
    for key, hint in STYLE_RENDER_HINTS.items():
        if key in text and hint not in seen:
            seen.append(hint)
    return ". ".join(seen)


def build_image_prompt(document: StoryDocument, scene: Scene, project: Project) -> str:
    """Scene prompt plus explicit character-consistency guidance.

    This never promises identical faces: it repeats the cast descriptions so the
    image model has the best chance, and the user reviews every image. Only
    English descriptors are repeated; non-Latin text is dropped.
    """
    parts = [clean_prompt(scene.visual_prompt)]
    cast = [character for character in document.characters if character.id in scene.characters]
    described = []
    for character in cast:
        name = english_only(character.name or "")
        # Age and gender come from the profile too: without them the same cast
        # drifts between a child and an adult from scene to scene.
        bits = [
            english_only(value or "")
            for value in (character.age, character.gender, character.appearance)
        ]
        clothing = english_only(character.clothing or "")
        if clothing:
            bits.append(f"wearing {clothing}")
        # Canonical identity: repeated verbatim in every scene so a costume or
        # face trait never drifts just because one scene says less about it.
        identity = english_only(character.identity_notes or "")
        if identity:
            bits.append(identity)
        palette = english_only(character.palette or "")
        if palette:
            bits.append(f"palette {palette}")
        props = english_only(character.signature_props or "")
        if props:
            bits.append(f"always has {props}")
        detail = ", ".join(bit for bit in bits if bit)
        if not detail:
            continue
        described.append(f"{name}: {detail}" if name else detail)
    if described:
        parts.append(
            "Character consistency (keep these exact people): "
            + "; ".join(described)
            + "."
        )
    direction = [
        ("shot", english_only(scene.shot or "")),
        ("camera", english_only(scene.camera or "")),
        ("lighting", english_only(scene.lighting or "")),
    ]
    written = [f"{name}: {value}" for name, value in direction if value]
    if written:
        parts.append("Direction (" + "; ".join(written) + ").")
    continuity = english_only(scene.continuity or "")
    if continuity:
        parts.append(f"Continuity: {continuity}.")
    hint = style_render_hint(project.style)
    parts.append(
        f"Style: {project.style}. "
        + (f"Render: {hint}. " if hint else "")
        + f"Aspect ratio {project.aspect_ratio}, cinematic drama still."
    )
    return clean_prompt("\n\n".join(part for part in parts if part))


def scene_dir(settings: Settings, project: Project, scene_id: str) -> Path:
    path = project_root(settings, project) / "scenes" / scene_id
    path.mkdir(parents=True, exist_ok=True)
    return path


# --------------------------------------------------------------------------- #
# Stage progression
# --------------------------------------------------------------------------- #

_STAGE_ORDER = {stage: index for index, stage in enumerate(STAGES)}


def forward_stage(settings: Settings, project: Project, stage: str) -> str:
    """Move the project forward; never backwards, never out of a render."""
    with get_db(settings) as conn:
        row = conn.execute("SELECT stage FROM projects WHERE id = ?", (project.id,)).fetchone()
        current = row["stage"] if row else project.stage
        if stage == current or current == "COMPLETED":
            return current
        if _STAGE_ORDER.get(stage, 0) <= _STAGE_ORDER.get(current, 0):
            return current
        conn.execute(
            "UPDATE projects SET stage = ?, updated_at = ? WHERE id = ?",
            (stage, utcnow(), project.id),
        )
    return stage


def advance_stage(settings: Settings, project: Project, document: StoryDocument) -> str:
    """Move the project forward when every scene has approved media."""
    if not document.scenes:
        return project.stage
    current = project.stage
    approved_clips = {
        asset["scene_id"]
        for asset_type in ("scene_clip", "scene_lipsync")
        for asset in list_assets(settings, project.id, asset_type=asset_type)
        if asset["status"] == "approved"
    }
    approved_images = {
        asset["scene_id"]
        for asset in list_assets(settings, project.id, asset_type="scene_image")
        if asset["status"] == "approved"
    }
    scene_ids = {scene.id for scene in document.scenes}

    target = current
    if scene_ids and scene_ids <= approved_images:
        target = "IMAGES_READY"
    if scene_ids and scene_ids <= approved_clips:
        target = "VIDEO_CLIPS_READY"

    return forward_stage(settings, project, target)


# --------------------------------------------------------------------------- #
# Image prompts per target: character, location, prop, concept, scene
# --------------------------------------------------------------------------- #

def _style(project: Project) -> str:
    return project.style.strip() or "cinematic storybook illustration"


def build_prompt(
    document: StoryDocument,
    project: Project,
    target: str,
    scene: Scene | None = None,
    character: StoryCharacter | None = None,
) -> str:
    """The prompt one image target would receive, before any engine sees it."""
    visual_style = _style(project)
    if target == "character" and character is not None:
        # Image encoders only read Latin script; Nepali metadata would be pure
        # noise and every sheet would collapse into the same generic drawing.
        name = (character.name or "").strip() or "the character"
        parts = [f"{visual_style} character reference sheet of {name}"]
        for label, value in (
            ("role", character.role),
            ("age", character.age),
            ("gender", character.gender),
            (None, character.appearance),
            (None, character.clothing),
            (None, character.identity_notes),
            ("palette", character.palette),
            ("signature props", character.signature_props),
            ("personality", character.personality),
        ):
            text = english_only(value or "")
            if text:
                parts.append(f"{label}: {text}" if label else text)
        parts.append(
            "full body, front and three-quarter views, neutral background, "
            "consistent design, no text"
        )
        return ". ".join(parts)
    if target == "location":
        location = english_only((scene.location if scene else "") or "") or "the location"
        when = english_only((scene.time if scene else "") or "") or "day"
        return (
            f"{visual_style} location design of {location} at {when}. "
            "Empty set, no people, wide establishing shot, no text"
        )
    if target == "prop":
        context = english_only((scene.title if scene else document.title) or "") or "the scene"
        return (
            f"{visual_style} prop and costume detail study for '{context}'. "
            "Close product-style shot, plain background, no people, no text"
        )
    if target == "other":
        context = (
            english_only((scene.action if scene else "") or "")
            or project.idea
            or project.title
        )
        return (
            f"{visual_style} concept art for '{project.title}': {context}. "
            "No text, no watermark"
        )
    if scene is None:
        raise MediaError("Pick a scene for this image.")
    return build_image_prompt(document, scene, project)
