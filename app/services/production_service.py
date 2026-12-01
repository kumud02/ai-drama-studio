"""Dependency inputs, fingerprints, reuse checks and scoped invalidation.

Phase 1 of the production-flow plan. Every generated asset records the exact
inputs that produced it under ``media_assets.settings["inputs"]`` (plus a
sha256 fingerprint of them). Production can then:

- reuse an asset whose stored inputs still match the current ones;
- mark only the assets whose inputs changed as ``stale`` (never delete);
- regenerate only the stale/missing work.

Nothing here calls a model: generation is injected as a ``generate`` callable,
so the routes keep owning engine selection while this module owns the "is this
asset still current?" decision. Assets from before this phase have no inputs;
they are treated as ``legacy`` and adopted in place rather than regenerated.
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime

from ..config import Settings
from ..database import get_db, utcnow
from ..models.project import Project
from ..models.story import Scene, StoryDocument
from . import (
    assembly_service,
    dialogue_drafts,
    lock_service,
    media_service,
    tts_service,
    video_service,
)

INPUTS_KEY = "inputs"
FINGERPRINT_KEY = "fingerprint"
STALE_REASON_KEY = "stale_reason"

# Which lock protects each asset type (subtitles/music have their own rules).
LOCK_KIND = {
    "scene_image": "image",
    "scene_clip": "clip",
    "scene_lipsync": "clip",
    "narration": "narration",
    "voice_line": "narration",
    "music": "soundtrack",
    "character_reference": "character",
}

_STAGE_DIRECTION = re.compile(r"\([^)]*\)")


# --------------------------------------------------------------------------- #
# Fingerprints
# --------------------------------------------------------------------------- #

def canonical(payload: dict) -> str:
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def hash_inputs(inputs: dict) -> str:
    return hashlib.sha256(canonical(inputs).encode("utf-8")).hexdigest()


def image_inputs(
    *,
    prompt: str,
    style: str,
    aspect_ratio: str,
    provider: str,
    model: str,
    references: list[str],
    prompt_auto: bool,
) -> dict:
    return {
        "kind": "scene_image",
        "prompt": prompt,
        "style": style,
        "aspect_ratio": aspect_ratio,
        "provider": provider,
        "model": model,
        "references": list(references),
        "prompt_auto": bool(prompt_auto),
    }


def clip_inputs(
    *,
    source_image_id: str,
    source_image_fingerprint: str,
    prompt: str,
    action: str,
    provider: str,
    model: str,
    duration_sec: float,
    prompt_auto: bool,
    camera: str = "",
    shot: str = "",
) -> dict:
    return {
        "kind": "scene_clip",
        "source_image_id": source_image_id,
        "source_image_fingerprint": source_image_fingerprint,
        "prompt": prompt,
        "action": action,
        "camera": camera,
        "shot": shot,
        "provider": provider,
        "model": model,
        "duration_sec": round(float(duration_sec or 0.0), 3),
        "prompt_auto": bool(prompt_auto),
    }


def voice_inputs(
    *,
    text: str,
    provider: str,
    model: str,
    voice: str,
    language: str,
    speed: float,
    silent: bool = False,
) -> dict:
    return {
        "kind": "voice",
        "text": text,
        "provider": provider,
        "model": model,
        "voice": voice,
        "language": language,
        "speed": round(float(speed or 1.0), 3),
        "silent": bool(silent),
    }


def subtitle_inputs(
    *,
    text: str,
    provider: str,
    model: str,
    scene_hash: str = "",
) -> dict:
    return {
        "kind": "subtitle",
        "text": text,
        "provider": provider,
        "model": model,
        "scene_hash": scene_hash,
    }


def music_inputs(*, style: str, duration_sec: float, auto: bool = False) -> dict:
    return {
        "kind": "music",
        "style": style,
        "duration_sec": round(float(duration_sec or 0.0), 3),
        "auto": bool(auto),
    }


# --------------------------------------------------------------------------- #
# Reading and writing an asset's inputs
# --------------------------------------------------------------------------- #

def inputs_of(asset: dict | None) -> dict:
    settings = (asset or {}).get("settings") or {}
    stored = settings.get(INPUTS_KEY)
    return stored if isinstance(stored, dict) else {}


def fingerprint_of(asset: dict | None) -> str:
    return str(((asset or {}).get("settings") or {}).get(FINGERPRINT_KEY) or "")


def _comparable_inputs(inputs: dict) -> dict:
    """Inputs as they should be compared: prompts canonicalised, not reworded.

    Prompts are cleaned on the way to the model, so a cleaner upgrade alone must
    never make existing work look outdated. Both sides go through the same
    cleanup, which keeps approved images and clips current while still
    catching real changes to the scene text.
    """
    text = inputs.get("prompt")
    if not isinstance(text, str):
        return inputs
    cleaned = media_service.clean_prompt(text)
    return inputs if cleaned == text else {**inputs, "prompt": cleaned}


def is_current(asset: dict | None, inputs: dict) -> bool:
    stored = inputs_of(asset)
    return bool(stored) and _comparable_inputs(stored) == _comparable_inputs(inputs)


def stamp(settings: Settings, project_id: str, asset: dict, inputs: dict) -> dict:
    """Record what this asset was built from (and the hash of it)."""
    return media_service.update_options(
        settings,
        project_id,
        asset["id"],
        {INPUTS_KEY: inputs, FINGERPRINT_KEY: hash_inputs(inputs)},
    )


def _lock_kind(asset_type: str) -> str:
    return LOCK_KIND.get(asset_type, "")


def _is_locked(
    settings: Settings, project: Project, asset_type: str, scene_id: str | None
) -> bool:
    kind = _lock_kind(asset_type)
    if not kind:
        return False
    return lock_service.is_locked(settings, project.id, kind, scene_id or "")


def mark_stale(settings: Settings, project_id: str, asset: dict, reason: str) -> bool:
    """Mark one asset stale unless its own lock protects it."""
    if asset.get("status") not in {"approved", "ready"}:
        return False
    kind = _lock_kind(asset["asset_type"])
    if kind and lock_service.is_locked(
        settings, project_id, kind, asset.get("scene_id") or ""
    ):
        return False
    media_service.set_status(settings, project_id, asset["id"], "stale")
    media_service.update_options(
        settings, project_id, asset["id"], {STALE_REASON_KEY: reason}
    )
    return True


# --------------------------------------------------------------------------- #
# Reference fingerprints (character identity anchors)
# --------------------------------------------------------------------------- #

def reference_version(asset: dict | None) -> int:
    """The approved sheet's version (0 when it was never stamped)."""
    try:
        return int(((asset or {}).get("settings") or {}).get("version") or 0)
    except (TypeError, ValueError):
        return 0


def reference_fingerprint_map(
    settings: Settings, project: Project, scene: Scene
) -> dict[str, str]:
    """Approved cast sheets as ``{file path: fingerprint}``.

    The fingerprint is the asset identity plus its approval time, so replacing
    or re-approving a sheet invalidates exactly the scenes that use it. The map
    lets a real generation record only the sheets it actually sent to the engine.
    """
    mapping: dict[str, str] = {}
    for asset in media_service.list_assets(
        settings, project.id, asset_type="character_reference"
    ):
        character_id = asset.get("character_id") or ""
        if asset["status"] != "approved" or character_id not in (scene.characters or []):
            continue
        try:
            path = media_service.absolute_path(settings, project, asset["file_path"])
        except media_service.MediaError:
            continue
        mapping[str(path)] = f"{asset['id']}:{asset.get('updated_at') or ''}"
    return mapping


def reference_fingerprints(
    settings: Settings, project: Project, scene: Scene
) -> list[str]:
    """Approved reference fingerprints for this scene's cast, in cast order."""
    mapping = reference_fingerprint_map(settings, project, scene)
    approved: dict[str, str] = {}
    for asset in media_service.list_assets(
        settings, project.id, asset_type="character_reference"
    ):
        character_id = asset.get("character_id") or ""
        if asset["status"] != "approved" or character_id not in (scene.characters or []):
            continue
        try:
            path = media_service.absolute_path(settings, project, asset["file_path"])
        except media_service.MediaError:
            continue
        fingerprint = mapping.get(str(path))
        if fingerprint and character_id not in approved:
            approved[character_id] = fingerprint
    return [approved[cid] for cid in (scene.characters or []) if cid in approved]


def scene_image_inputs(
    settings: Settings,
    project: Project,
    scene: Scene,
    *,
    provider: str,
    model: str,
    prompt: str = "",
    document: StoryDocument,
) -> dict:
    text = (prompt or "").strip() or media_service.build_image_prompt(
        document, scene, project
    )
    return image_inputs(
        prompt=text,
        style=project.style,
        aspect_ratio=project.aspect_ratio,
        provider=provider,
        model=model,
        references=reference_fingerprints(settings, project, scene),
        prompt_auto=not (prompt or "").strip(),
    )


def current_scene_image(
    settings: Settings,
    project: Project,
    document: StoryDocument,
    scene: Scene,
    *,
    provider: str,
    model: str,
    prompt: str = "",
) -> dict | None:
    """An approved/ready image whose inputs still match; legacy ones adopted."""
    inputs = scene_image_inputs(
        settings, project, scene, provider=provider, model=model, prompt=prompt,
        document=document,
    )
    for asset in media_service.list_assets(
        settings, project.id, asset_type="scene_image", scene_id=scene.id
    ):
        if asset["status"] not in {"approved", "ready"}:
            continue
        if is_current(asset, inputs):
            return asset
        if not inputs_of(asset) and asset["status"] == "approved":
            return stamp(settings, project.id, asset, inputs)
    return None


# --------------------------------------------------------------------------- #
# Ensure (reuse or generate)
# --------------------------------------------------------------------------- #

def ensure(
    settings: Settings,
    project: Project,
    *,
    asset_type: str,
    inputs: dict,
    generate,
    scene_id: str | None = None,
    character_id: str | None = None,
    reason: str = "",
) -> dict:
    """Reuse a current asset, or mark outdated ones stale and generate once.

    ``generate`` is called only when no usable asset exists, and must return
    the registered asset dict. Locked assets are never marked stale or
    regenerated: the result is ``skipped`` with reason ``locked``.
    """
    expected = hash_inputs(inputs)
    assets = [
        asset
        for asset in media_service.list_assets(
            settings, project.id, asset_type=asset_type, scene_id=scene_id
        )
        if not character_id or asset.get("character_id") == character_id
    ]
    usable = [asset for asset in assets if asset["status"] in {"approved", "ready"}]
    # An exact match anywhere in the list wins before anything is regenerated.
    for asset in usable:
        if is_current(asset, inputs):
            return {
                "action": "reused",
                "asset": asset,
                "fingerprint": expected,
                "inputs": inputs,
                "stale": [],
            }
    # Pre-fingerprint work: adopt one approved asset instead of redrawing it.
    for asset in usable:
        if not inputs_of(asset) and asset["status"] == "approved":
            adopted = stamp(settings, project.id, asset, inputs)
            return {
                "action": "reused",
                "asset": adopted,
                "fingerprint": expected,
                "inputs": inputs,
                "stale": [],
                "adopted": True,
            }

    locked = _is_locked(settings, project, asset_type, scene_id)
    stale: list[str] = []
    if locked:
        existing = next((a for a in assets if a["status"] == "approved"), None)
        return {
            "action": "skipped",
            "asset": existing or (assets[0] if assets else None),
            "fingerprint": expected,
            "inputs": inputs,
            "stale": [],
            "reason": "locked",
        }

    for asset in assets:
        # Only an approved asset can lose its "current" status; a ready asset is
        # still under review, so it is simply superseded.
        if asset["status"] == "approved" and _comparable_inputs(
            inputs_of(asset)
        ) != _comparable_inputs(inputs):
            if mark_stale(
                settings,
                project.id,
                asset,
                reason or f"{asset_type} inputs changed",
            ):
                stale.append(asset["id"])

    asset = generate()
    stamped = stamp(settings, project.id, asset, inputs)
    return {
        "action": "generated",
        "asset": stamped,
        "fingerprint": expected,
        "inputs": inputs,
        "stale": stale,
    }


def ensure_scene_image(
    settings: Settings,
    project: Project,
    document: StoryDocument,
    scene: Scene,
    *,
    provider: str,
    model: str,
    prompt: str,
    generate,
) -> dict:
    inputs = scene_image_inputs(
        settings, project, scene, provider=provider, model=model, prompt=prompt,
        document=document,
    )
    return ensure(
        settings,
        project,
        asset_type="scene_image",
        inputs=inputs,
        generate=generate,
        scene_id=scene.id,
        reason=f"scene {scene.id} image inputs changed",
    )


def ensure_clip(
    settings: Settings,
    project: Project,
    scene: Scene,
    *,
    source_image: dict,
    prompt: str,
    action: str,
    provider: str,
    model: str,
    duration_sec: float,
    prompt_auto: bool,
    camera: str = "",
    shot: str = "",
    generate,
) -> dict:
    inputs = clip_inputs(
        source_image_id=source_image["id"],
        source_image_fingerprint=fingerprint_of(source_image),
        prompt=prompt,
        action=action,
        provider=provider,
        model=model,
        duration_sec=duration_sec,
        prompt_auto=prompt_auto,
        camera=camera,
        shot=shot,
    )
    return ensure(
        settings,
        project,
        asset_type="scene_clip",
        inputs=inputs,
        generate=generate,
        scene_id=scene.id,
        reason=f"scene {scene.id} clip inputs changed",
    )


def ensure_voice(
    settings: Settings,
    project: Project,
    *,
    scene_id: str,
    inputs: dict,
    generate,
) -> dict:
    return ensure(
        settings,
        project,
        asset_type="narration",
        inputs=inputs,
        generate=generate,
        scene_id=scene_id,
        reason=f"scene {scene_id} voice inputs changed",
    )


def ensure_subtitle(
    settings: Settings,
    project: Project,
    *,
    scene_id: str,
    inputs: dict,
    generate,
) -> dict:
    return ensure(
        settings,
        project,
        asset_type="subtitle",
        inputs=inputs,
        generate=generate,
        scene_id=scene_id,
        reason=f"scene {scene_id} subtitles changed",
    )


def ensure_music(
    settings: Settings,
    project: Project,
    *,
    inputs: dict,
    generate,
) -> dict:
    return ensure(
        settings,
        project,
        asset_type="music",
        inputs=inputs,
        generate=generate,
        reason="music bed inputs changed",
    )


# --------------------------------------------------------------------------- #
# Scoped invalidation
# --------------------------------------------------------------------------- #

def _stale_dependent_clips(
    settings: Settings, project: Project, stale_image_ids: set[str]
) -> list[str]:
    stale: list[str] = []
    for clip in media_service.list_assets(
        settings, project.id, asset_type="scene_clip"
    ):
        if clip["status"] not in {"approved", "ready"}:
            continue
        if (inputs_of(clip).get("source_image_id") or "") in stale_image_ids:
            if mark_stale(settings, project.id, clip, "source image changed"):
                stale.append(clip["id"])
    return stale


def invalidate_style(settings: Settings, project: Project) -> dict:
    """A style/aspect change stales images, their clips and auto music beds."""
    stale_images: list[str] = []
    for asset in media_service.list_assets(
        settings, project.id, asset_type="scene_image"
    ):
        stored = inputs_of(asset)
        if not stored or asset["status"] not in {"approved", "ready"}:
            continue
        expected = {
            **stored,
            "style": project.style,
            "aspect_ratio": project.aspect_ratio,
        }
        if stored != expected and mark_stale(
            settings, project.id, asset, "project style changed"
        ):
            stale_images.append(asset["id"])
    stale_clips = _stale_dependent_clips(settings, project, set(stale_images))

    stale_music: list[str] = []
    for asset in media_service.list_assets(settings, project.id, asset_type="music"):
        stored = inputs_of(asset)
        if (
            stored
            and stored.get("auto")
            and asset["status"] in {"approved", "ready"}
            and stored.get("style") != project.style
        ):
            if mark_stale(settings, project.id, asset, "project style changed"):
                stale_music.append(asset["id"])
    return {"images": stale_images, "clips": stale_clips, "music": stale_music}


def invalidate_character(
    settings: Settings, project: Project, document: StoryDocument, character_id: str
) -> dict:
    """Only scenes whose cast includes this character lose their image/clip."""
    scenes = [
        scene
        for scene in document.scenes
        if character_id in (scene.characters or [])
    ]
    stale_images: list[str] = []
    for scene in scenes:
        expected_refs = reference_fingerprints(settings, project, scene)
        for asset in media_service.list_assets(
            settings, project.id, asset_type="scene_image", scene_id=scene.id
        ):
            stored = inputs_of(asset)
            if not stored or asset["status"] not in {"approved", "ready"}:
                continue
            expected = {**stored, "references": expected_refs}
            if stored != expected and mark_stale(
                settings, project.id, asset, f"reference changed: {character_id}"
            ):
                stale_images.append(asset["id"])
    stale_clips = _stale_dependent_clips(settings, project, set(stale_images))
    return {"images": stale_images, "clips": stale_clips, "scenes": [s.id for s in scenes]}


# A scene's clip keeps this much silence after its last word, so the voice ends
# before the shot does (and before a transition overlap starts).
CLIP_VOICE_PADDING_SEC = 0.35


def planned_scene_seconds(
    settings: Settings,
    project: Project,
    document: StoryDocument,
    scene: Scene,
    provider: str = "",
) -> float:
    """How long this scene's clip should run: at least its voice, at least a share.

    Approved audio is measured, so a regenerated clip covers the take that
    already exists; before any voice exists the spoken text gives the estimate.
    The engine's native limit still wins (assembly then holds the last frame
    instead of cutting the voice), and the even split of the target stays the
    floor so a quiet scene keeps its planned length.
    """
    base = project.target_duration_sec / max(1, len(document.scenes))
    cap = video_service.max_scene_seconds(provider or "mock")
    speech = assembly_service.scene_speech_seconds(settings, project.id, scene.id)
    clip = assembly_service.effective_clip(settings, project.id, scene.id)
    if clip is not None:
        options = clip.get("settings") or {}
        inputs = options.get("inputs") if isinstance(options, dict) else None
        # Prefer the length the clip was requested at: the take it rendered may
        # be a frame or two off, and asking for that would rebuild the clip.
        requested = inputs.get("duration_sec") if isinstance(inputs, dict) else None
        existing = float(requested or clip["duration_sec"] or 0.0)
        # An approved clip that already holds this scene's voice stays as it is:
        # adding the voice does not invalidate a clip that covers it. A clip at
        # the engine's native limit stays too: no longer take can be animated.
        if existing and (not speech or speech <= existing or existing >= cap - 0.25):
            return round(existing, 3)
    if not speech:
        text = speech_text(scene)
        speech = tts_service.estimate_duration(text, 600.0) if text else 0.0
    wanted = max(base, speech + CLIP_VOICE_PADDING_SEC) if speech else base
    return round(min(wanted, cap), 3)


def speech_text(scene: Scene, accepted: dict[int, str] | None = None) -> str:
    """The spoken text of a scene, without stage directions.

    `accepted` carries reviewer-approved spoken drafts by line index; they are
    used only where the screenplay line still matches (see dialogue_drafts).
    """
    accepted = accepted or {}
    lines = [
        spoken
        for index, line in enumerate(scene.dialogue)
        if (spoken := _STAGE_DIRECTION.sub("", accepted.get(index) or line.text).strip())
    ]
    if scene.narration.strip():
        lines.append(scene.narration.strip())
    return "\n".join(lines).strip()


def lip_sync_needed(scene: Scene) -> bool:
    """Whether a scene needs a lip-synced clip.

    An explicit ``speaks_on_screen`` wins (False = voice-over only, True = the
    face is on camera); otherwise a scene with dialogue is assumed to speak.
    """
    if scene.speaks_on_screen is not None:
        return bool(scene.speaks_on_screen)
    return bool(scene.dialogue)


def scene_hash(scene: Scene) -> str:
    return hash_inputs(scene.model_dump(mode="json"))


def invalidate_script(
    settings: Settings, project: Project, document: StoryDocument
) -> dict:
    """A script edit stales only the scenes whose inputs really changed."""
    stale_images: list[str] = []
    stale_clips: list[str] = []
    stale_voice: list[str] = []
    stale_subtitles: list[str] = []
    scenes = {scene.id: scene for scene in document.scenes}

    for asset in media_service.list_assets(
        settings, project.id, asset_type="scene_image"
    ):
        stored = inputs_of(asset)
        scene = scenes.get(asset.get("scene_id") or "")
        if (
            not stored
            or scene is None
            or asset["status"] not in {"approved", "ready"}
            or not stored.get("prompt_auto")
        ):
            continue
        expected = {
            **stored,
            "prompt": media_service.build_image_prompt(document, scene, project),
        }
        # Compare prompts the way they reach the model: dropping an id the
        # cleaner now removes is not a scene change worth redrawing for.
        if _comparable_inputs(stored) != _comparable_inputs(expected) and mark_stale(
            settings, project.id, asset, "scene text changed"
        ):
            stale_images.append(asset["id"])

    for asset in media_service.list_assets(
        settings, project.id, asset_type="scene_clip"
    ):
        stored = inputs_of(asset)
        scene = scenes.get(asset.get("scene_id") or "")
        if not stored or scene is None or asset["status"] not in {"approved", "ready"}:
            continue
        if stored.get("source_image_id") in set(stale_images):
            if mark_stale(settings, project.id, asset, "source image changed"):
                stale_clips.append(asset["id"])
            continue
        if stored.get("prompt_auto") and stored.get("action") != media_service.english_only(
            scene.action or ""
        ).strip():
            if mark_stale(settings, project.id, asset, "scene action changed"):
                stale_clips.append(asset["id"])
            continue
        direction = (
            media_service.english_only(scene.camera or "").strip(),
            media_service.english_only(scene.shot or "").strip(),
        )
        if stored.get("prompt_auto") and (
            (stored.get("camera") or ""),
            (stored.get("shot") or ""),
        ) != direction:
            if mark_stale(settings, project.id, asset, "scene direction changed"):
                stale_clips.append(asset["id"])

    for asset_type in ("narration", "voice_line"):
        for asset in media_service.list_assets(
            settings, project.id, asset_type=asset_type
        ):
            stored = inputs_of(asset)
            scene = scenes.get(asset.get("scene_id") or "")
            if not stored or scene is None or asset["status"] not in {"approved", "ready"}:
                continue
            accepted = dialogue_drafts.accepted_texts(settings, project.id, scene)
            if stored.get("text") != speech_text(scene, accepted):
                if mark_stale(settings, project.id, asset, "spoken text changed"):
                    stale_voice.append(asset["id"])

    for asset in media_service.list_assets(
        settings, project.id, asset_type="subtitle"
    ):
        stored = inputs_of(asset)
        scene = scenes.get(asset.get("scene_id") or "")
        if (
            not stored
            or scene is None
            or asset["status"] not in {"approved", "ready"}
            or stored.get("provider") == "user"
        ):
            continue
        if stored.get("scene_hash") and stored["scene_hash"] != scene_hash(scene):
            if mark_stale(settings, project.id, asset, "scene text changed"):
                stale_subtitles.append(asset["id"])

    return {
        "images": stale_images,
        "clips": stale_clips,
        "voice": stale_voice,
        "subtitles": stale_subtitles,
    }


# --------------------------------------------------------------------------- #
# Pre-flight review
# --------------------------------------------------------------------------- #

def preflight(settings: Settings, project: Project, document: StoryDocument | None) -> dict:
    """The short review that should happen before a full production run.

    Story → script lock → character voices → dialogue takes. A fresh Start is
    gated on the story and script rows; the rest is advisory so the drawer can
    offer a fix while production keeps its existing reuse rules.
    """
    scenes = document.scenes if document else []
    characters = document.characters if document else []
    lines = [
        (scene, index, scene.dialogue[index])
        for scene in scenes
        for index in range(len(scene.dialogue))
    ]
    has_story = document is not None and bool(scenes)
    script_locked = lock_service.is_locked(
        settings, project.id, "script", ""
    ) or lock_service.is_locked(settings, project.id, "story", "")

    speaker_ids: list[str] = []
    for _scene, _index, line in lines:
        if line.character_id and line.character_id not in speaker_ids:
            speaker_ids.append(line.character_id)
    with get_db(settings) as conn:
        rows = conn.execute(
            "SELECT character_id FROM voice_profiles "
            "WHERE project_id = ? AND voice_id <> ''",
            (project.id,),
        ).fetchall()
    voiced = {row["character_id"] for row in rows}
    missing_voices = []
    for character_id in speaker_ids:
        if character_id in voiced:
            continue
        character = next((item for item in characters if item.id == character_id), None)
        missing_voices.append((character.name or character_id) if character else character_id)

    takes: dict[tuple[str, int], dict] = {}
    for asset in media_service.list_assets(settings, project.id, asset_type="voice_line"):
        options = asset.get("settings") or {}
        index = options.get("line_index")
        if isinstance(index, int) and asset.get("scene_id"):
            takes.setdefault((asset["scene_id"], index), options)
    accepted_by_scene = {
        scene.id: dialogue_drafts.accepted_texts(settings, project.id, scene)
        for scene in scenes
    }
    scene_orders = {scene.id: position for position, scene in enumerate(scenes, start=1)}
    tested = 0
    untested: list[dict] = []
    for scene, index, line in lines:
        options = takes.get((scene.id, index))
        reason = ""
        if not options:
            reason = "No take yet"
        # A take for an older screenplay line, or for a spoken version that has
        # since been re-accepted, is not a tested take.
        elif (options.get("source_text") or "").strip() != (line.text or "").strip():
            reason = "The screenplay line changed"
        else:
            accepted = (accepted_by_scene.get(scene.id) or {}).get(index, "")
            stored = options.get("accepted_text")
            if isinstance(stored, str):
                take_accepted = stored.strip()
            else:
                # Older takes only recorded whether an accepted version was used.
                # An accepted take from then cannot be matched to today's text, so
                # it is untested until it is taken again.
                take_accepted = None if options.get("naturalized") else ""
            if take_accepted != (accepted or "").strip():
                reason = "The accepted spoken text changed"
        if reason:
            character = next(
                (item for item in characters if item.id == line.character_id), None
            )
            untested.append(
                {
                    "scene_id": scene.id,
                    "scene_title": scene.title or scene.id,
                    "scene_order": scene_orders.get(scene.id, 0),
                    "line_index": index,
                    "character_id": line.character_id,
                    "character_name": (character.name or character.id)
                    if character
                    else (line.character_id or "Narrator"),
                    "text": line.text or "",
                    "reason": reason,
                }
            )
            continue
        tested += 1

    total_lines = len(lines)
    missing_takes = total_lines - tested
    checks = [
        {
            "id": "story",
            "title": "Story",
            "ok": has_story,
            "detail": (
                f"{len(scenes)} scenes · {len(characters)} characters"
                if has_story
                else "No story yet"
            ),
            "action": "story",
        },
        {
            "id": "script",
            "title": "Script locked",
            "ok": script_locked,
            "detail": (
                "Locked — text and casting are fixed"
                if script_locked
                else "Not locked — lock it before production"
            ),
            "action": "script",
        },
        {
            "id": "voices",
            "title": "Character voices",
            "ok": not missing_voices,
            "total": len(speaker_ids),
            "remaining": len(missing_voices),
            "detail": (
                "No speaking characters to cast"
                if not speaker_ids
                else (
                    f"{len(speaker_ids) - len(missing_voices)}/{len(speaker_ids)} speaking characters voiced"
                    + (f" · missing {', '.join(missing_voices[:3])}" if missing_voices else "")
                )
            ),
            "action": "characters",
        },
        {
            "id": "dialogue",
            "title": "Dialogue tested",
            "ok": total_lines == 0 or not missing_takes,
            "total": total_lines,
            "tested": tested,
            "remaining": missing_takes,
            "items": untested,
            "detail": (
                "No dialogue lines"
                if total_lines == 0
                else (
                    f"{tested}/{total_lines} tested"
                    if not missing_takes
                    else f"{tested}/{total_lines} tested · {missing_takes} still to test"
                )
            ),
            "action": "script",
        },
    ]
    open_checks = sum(1 for check in checks if not check["ok"])
    return {"checks": checks, "ready": open_checks == 0, "open": open_checks}

# --------------------------------------------------------------------------- #
# Pre-export validation
# --------------------------------------------------------------------------- #

# Only these stop a render: without story, ordered scenes, one readable clip per
# scene and a working FFmpeg there is nothing to assemble. Everything else is a
# warning, so finished work is never stranded by a missing nicety.
RENDER_BLOCKING = {
    "missing_story",
    "invalid_scene_order",
    "missing_clip",
    "unreadable_clip",
    "invalid_clip_duration",
    "missing_ffmpeg",
    "unsupported_aspect",
    "output_not_writable",
}


def validate(
    settings: Settings, project: Project, document: StoryDocument | None
) -> dict:
    """Checklist for export: what is missing, what is stale, what can render."""
    checks: list[dict] = []

    def add(
        code: str,
        severity: str,
        message: str,
        *,
        scene_id: str = "",
        asset_id: str = "",
        action: str = "",
    ) -> None:
        checks.append(
            {
                "code": code,
                "severity": severity,
                "message": message,
                "scene_id": scene_id,
                "asset_id": asset_id,
                "action": action,
                "blocks_render": code in RENDER_BLOCKING,
            }
        )

    if document is None or not document.scenes:
        add(
            "missing_story",
            "error",
            "Generate a story with at least one scene before exporting.",
            action="Generate the story",
        )
        return _report(checks)

    ids = [scene.id for scene in document.scenes]
    if any(not scene_id for scene_id in ids) or len(set(ids)) != len(ids):
        add(
            "invalid_scene_order",
            "error",
            "Scene ids are missing or duplicated; each scene needs a stable id.",
            action="Fix the scene ids in the script",
        )

    assets = media_service.list_assets(settings, project.id)
    by_scene: dict[str, list[dict]] = {}
    for asset in assets:
        if asset.get("scene_id"):
            by_scene.setdefault(asset["scene_id"], []).append(asset)

    approved_refs = {
        asset["character_id"]
        for asset in assets
        if asset["asset_type"] == "character_reference"
        and asset["status"] == "approved"
        and asset.get("character_id")
    }
    known_cast = {character.id for character in document.characters}
    cast = {
        character_id
        for scene in document.scenes
        for character_id in (scene.characters or [])
        if character_id
    }
    for character_id in sorted(cast - known_cast):
        add(
            "unknown_character",
            "warning",
            f"Scene cast references an unknown character: {character_id}.",
            action="Fix the cast in the script",
        )
    for character_id in sorted(cast - approved_refs):
        add(
            "missing_reference",
            "warning",
            f"{character_id} has no approved reference image, so new scene images "
            "cannot keep that face consistent.",
            asset_id="",
            action="Generate and approve a character reference",
        )

    import shutil  # local: validation only

    from . import assembly_service, ffmpeg_service

    if not ffmpeg_service.binary("ffmpeg") or not ffmpeg_service.binary("ffprobe"):
        add(
            "missing_ffmpeg",
            "error",
            "FFmpeg/ffprobe is not installed, so the export cannot render or verify.",
            action="Install FFmpeg",
        )
    try:
        ffmpeg_service.frame_size(project.aspect_ratio)
    except Exception:  # noqa: BLE001 - any failure means the ratio is unusable
        add(
            "unsupported_aspect",
            "error",
            f"Aspect ratio '{project.aspect_ratio}' cannot be rendered.",
            action="Pick a supported aspect ratio",
        )
    root = media_service.project_root(settings, project)
    try:
        (root / "exports").mkdir(parents=True, exist_ok=True)
        writable = shutil.disk_usage(root).free > 0
    except OSError:
        writable = False
    if not writable:
        add(
            "output_not_writable",
            "error",
            "The project's exports folder is not writable.",
            action="Check disk space and permissions",
        )

    total_duration = 0.0
    for scene in document.scenes:
        scene_assets = by_scene.get(scene.id, [])
        image = media_service.approved_for_scene(
            settings, project.id, scene.id, "scene_image"
        )
        if image is None:
            stale = next(
                (asset for asset in scene_assets if asset["asset_type"] == "scene_image"
                 and asset["status"] == "stale"),
                None,
            )
            if stale is not None:
                add(
                    "stale_image",
                    "warning",
                    f"{scene.id}: the approved image is out of date "
                    f"({(stale.get('settings') or {}).get('stale_reason') or 'inputs changed'}).",
                    scene_id=scene.id,
                    asset_id=stale["id"],
                    action="Regenerate the scene image",
                )
            else:
                add(
                    "missing_image",
                    "warning",
                    f"{scene.id} has no approved image.",
                    scene_id=scene.id,
                    action="Generate and approve a scene image",
                )
        else:
            try:
                image_path = media_service.absolute_path(
                    settings, project, image["file_path"]
                )
                if not image_path.is_file():
                    raise OSError
            except (OSError, media_service.MediaError):
                add(
                    "unreadable_image",
                    "warning",
                    f"{scene.id}: the approved image file is missing on disk.",
                    scene_id=scene.id,
                    asset_id=image["id"],
                    action="Regenerate the scene image",
                )

        clip = assembly_service.effective_clip(settings, project.id, scene.id)
        if clip is None:
            add(
                "missing_clip",
                "error",
                "Approve a clip for every scene first. Missing: " + scene.id,
                scene_id=scene.id,
                action="Generate and approve a clip",
            )
        else:
            try:
                clip_path = media_service.absolute_path(
                    settings, project, clip["file_path"]
                )
                exists = clip_path.is_file()
            except media_service.MediaError:
                exists = False
            if not exists:
                add(
                    "unreadable_clip",
                    "error",
                    f"{scene.id}: the approved clip file is missing on disk.",
                    scene_id=scene.id,
                    asset_id=clip["id"],
                    action="Regenerate the clip",
                )
            duration = float(clip.get("duration_sec") or 0)
            if duration <= 0 and exists:
                # Stored metadata can be missing; the renderer measures the file,
                # so validation measures it the same way instead of blocking.
                try:
                    duration = float(ffmpeg_service.probe(clip_path).get("duration_sec") or 0)
                except Exception:  # noqa: BLE001 - an unprobeable clip blocks below
                    duration = 0
            if duration <= 0:
                add(
                    "invalid_clip_duration",
                    "error",
                    f"{scene.id}: the clip has no readable duration.",
                    scene_id=scene.id,
                    asset_id=clip["id"],
                    action="Regenerate the clip",
                )
            else:
                total_duration += duration

        voiced = any(
            asset["asset_type"] in {"narration", "voice_line"}
            and asset["status"] == "approved"
            for asset in scene_assets
        )
        if speech_text(scene) and not voiced:
            add(
                "missing_voice",
                "warning",
                f"{scene.id}: the scene has spoken text but no approved voice audio.",
                scene_id=scene.id,
                action="Generate narration or dialogue voice",
            )
        if lip_sync_needed(scene):
            for name in ("camera", "shot"):
                if not (getattr(scene, name) or "").strip():
                    add(
                        f"missing_{name}",
                        "warning",
                        f"{scene.id}: on-screen dialogue scene has no {name} direction.",
                        scene_id=scene.id,
                        action=f"Add a {name} to the scene",
                    )
        if lip_sync_needed(scene) and not any(
            asset["asset_type"] == "scene_lipsync" and asset["status"] == "approved"
            for asset in scene_assets
        ):
            add(
                "missing_lipsync",
                "warning",
                f"{scene.id}: the scene has on-screen dialogue without a lip-synced clip.",
                scene_id=scene.id,
                action="Lip-sync the scene or accept the plain clip",
            )
        if not any(
            asset["asset_type"] == "subtitle" and asset["status"] == "approved"
            for asset in scene_assets
        ):
            add(
                "missing_subtitle",
                "warning",
                f"{scene.id} has no approved subtitles (the export generates them from the script).",
                scene_id=scene.id,
                action="Review or generate subtitles",
            )

    if not any(
        asset["asset_type"] == "music" and asset["status"] == "approved" for asset in assets
    ):
        add(
            "missing_music",
            "warning",
            "No approved music bed; the export synthesizes one from the project style.",
            action="Approve or upload a music bed",
        )

    if document.scenes and total_duration:
        target = float(project.target_duration_sec or 0)
        if target > 0 and abs(total_duration - target) > target * 0.35:
            add(
                "duration_off_target",
                "warning",
                f"The clips total {round(total_duration, 1)}s against a "
                f"{int(target)}s target.",
                action="Adjust scene count or clip lengths",
            )
    return _report(checks)


def _report(checks: list[dict]) -> dict:
    errors = [check for check in checks if check["severity"] == "error"]
    warnings = [check for check in checks if check["severity"] == "warning"]
    return {
        "ok": not errors,
        "render_ok": not any(check["blocks_render"] for check in checks),
        "errors": errors,
        "warnings": warnings,
        "checks": checks,
    }


# --------------------------------------------------------------------------- #
# Post-render verification
# --------------------------------------------------------------------------- #

def verify_export(settings: Settings, project: Project, result: dict) -> dict:
    """Confirm the MP4 exists, probes, and matches the settings we asked for."""
    from . import ffmpeg_service

    issues: list[str] = []
    try:
        path = media_service.absolute_path(settings, project, result["file_path"])
    except (KeyError, media_service.MediaError):
        return {"ok": False, "issues": ["The export has no readable path."]}
    if not path.is_file():
        return {"ok": False, "issues": ["The export file was not written."]}
    size = path.stat().st_size
    if size <= 0:
        issues.append("The export file is empty.")
    probe: dict = {}
    try:
        probe = ffmpeg_service.probe(path)
    except Exception as exc:  # noqa: BLE001 - any probe failure is a verification failure
        issues.append(f"The export could not be probed: {exc}")
    if probe:
        if not probe.get("duration_sec"):
            issues.append("The export has no readable duration.")
        if not probe.get("video_codec"):
            issues.append("The export has no video stream.")
        if not probe.get("has_audio"):
            issues.append("The export has no audio stream.")
        expected = result.get("duration_sec") or 0
        actual = probe.get("duration_sec") or 0
        if expected and actual and abs(actual - float(expected)) > 1.5:
            issues.append(
                f"The export is {actual}s long but {round(float(expected), 1)}s was expected."
            )
        width, height = ffmpeg_service.frame_size(project.aspect_ratio)
        if probe.get("width") and probe["width"] != width:
            issues.append(f"Width is {probe['width']}px, expected {width}px.")
        if probe.get("height") and probe["height"] != height:
            issues.append(f"Height is {probe['height']}px, expected {height}px.")
    return {
        "ok": not issues,
        "issues": issues,
        "path": str(path),
        "size_bytes": size,
        "duration_sec": probe.get("duration_sec"),
        "width": probe.get("width"),
        "height": probe.get("height"),
        "video_codec": probe.get("video_codec"),
        "audio_codec": probe.get("audio_codec"),
    }


# --------------------------------------------------------------------------- #
# Production runs (cursor + readable log)
# --------------------------------------------------------------------------- #

RUN_STATUSES = {"running", "paused", "failed", "cancelled", "completed"}
LOG_LIMIT = 300


def _run_row(row) -> dict:
    import json as _json

    run = dict(row)
    for key in ("options", "log", "result"):
        raw = run.get(key) or ("[]" if key == "log" else "{}")
        try:
            run[key] = _json.loads(raw)
        except ValueError:
            run[key] = [] if key == "log" else {}
    return run


def create_run(
    settings: Settings, project_id: str, options: dict
) -> dict:
    import json as _json
    import uuid as _uuid

    run_id = str(_uuid.uuid4())
    now = utcnow()
    with get_db(settings) as conn:
        conn.execute(
            "INSERT INTO production_runs "
            "(id, project_id, status, stage, options, log, result, error, job_id, "
            " created_at, updated_at, finished_at) "
            "VALUES (?, ?, 'running', '', ?, '[]', '{}', '', '', ?, ?, '')",
            (run_id, project_id, _json.dumps(options), now, now),
        )
    run = get_run(settings, project_id, run_id)
    assert run is not None
    return run


def get_run(settings: Settings, project_id: str, run_id: str) -> dict | None:
    with get_db(settings) as conn:
        row = conn.execute(
            "SELECT * FROM production_runs WHERE id = ? AND project_id = ?",
            (run_id, project_id),
        ).fetchone()
    return _run_row(row) if row else None


def list_runs(settings: Settings, project_id: str, limit: int = 10) -> list[dict]:
    with get_db(settings) as conn:
        rows = conn.execute(
            "SELECT * FROM production_runs WHERE project_id = ? "
            "ORDER BY created_at DESC LIMIT ?",
            (project_id, limit),
        ).fetchall()
    return [_run_row(row) for row in rows]


def latest_run(
    settings: Settings, project_id: str, statuses: tuple[str, ...] | None = None
) -> dict | None:
    for run in list_runs(settings, project_id, limit=20):
        if statuses is None or run["status"] in statuses:
            return run
    return None


RUN_ACTIONS = ("generated", "reused", "skipped", "failed")


def summarize_run(run: dict | None, export: dict | None = None) -> dict | None:
    """What the run actually changed, counted from its own log.

    Progress notes (``rendering``), warnings and validation are deliberately not
    counted: the summary answers "what did this run produce or keep?" so the
    drawer can show a delta instead of making the user read the whole log.
    """
    if not run:
        return None
    stages: dict[str, dict] = {}
    for entry in run.get("log") or []:
        action = str(entry.get("action") or "")
        if action not in RUN_ACTIONS:
            continue
        stage = str(entry.get("stage") or "run")
        bucket = stages.setdefault(
            stage,
            {"stage": stage, **{key: 0 for key in RUN_ACTIONS}},
        )
        bucket[action] += 1
    totals = {key: sum(bucket[key] for bucket in stages.values()) for key in RUN_ACTIONS}
    duration = None
    start, finish = run.get("created_at"), run.get("finished_at") or run.get("updated_at")
    if start and finish:
        try:
            seconds = (
                datetime.fromisoformat(finish.replace("Z", "+00:00"))
                - datetime.fromisoformat(start.replace("Z", "+00:00"))
            ).total_seconds()
            duration = max(0, round(seconds))
        except ValueError:
            duration = None
    return {
        "status": run.get("status") or "",
        "stage": run.get("stage") or "",
        "error": run.get("error") or "",
        "duration_sec": duration,
        **totals,
        "stages": list(stages.values()),
        "export": export,
        "has_export": bool(export),
    }


def update_run(settings: Settings, run_id: str, **fields) -> dict | None:
    import json as _json

    allowed = {"status", "stage", "error", "job_id", "result", "finished_at"}
    values: list = []
    assignments: list[str] = []
    for key, value in fields.items():
        if key not in allowed:
            raise ValueError(f"Unknown production run field: {key}")
        assignments.append(f"{key} = ?")
        values.append(_json.dumps(value) if key == "result" else value)
    if not assignments:
        return None
    now = utcnow()
    assignments.append("updated_at = ?")
    values.extend([now, run_id])
    with get_db(settings) as conn:
        conn.execute(
            f"UPDATE production_runs SET {', '.join(assignments)} WHERE id = ?",
            values,
        )
        row = conn.execute(
            "SELECT * FROM production_runs WHERE id = ?", (run_id,)
        ).fetchone()
    return _run_row(row) if row else None


def append_log(settings: Settings, run_id: str, entry: dict) -> None:
    import json as _json

    with get_db(settings) as conn:
        row = conn.execute(
            "SELECT log FROM production_runs WHERE id = ?", (run_id,)
        ).fetchone()
        if row is None:
            return
        try:
            log = _json.loads(row["log"] or "[]")
        except ValueError:
            log = []
        log.append(entry)
        log = log[-LOG_LIMIT:]
        conn.execute(
            "UPDATE production_runs SET log = ?, updated_at = ? WHERE id = ?",
            (_json.dumps(log), utcnow(), run_id),
        )


# --------------------------------------------------------------------------- #
# Per-scene checklist (what each scene has, and what blocks it)
# --------------------------------------------------------------------------- #

def _asset_state(
    scene_assets: list[dict], asset_types: tuple[str, ...]
) -> dict:
    """approved > review-ready > stale > missing, newest first within a state."""
    for wanted, state in (("approved", "approved"), ("ready", "review"), ("stale", "stale")):
        for asset in scene_assets:
            if asset["asset_type"] in asset_types and asset["status"] == wanted:
                return {"status": state, "asset_id": asset["id"]}
    return {"status": "missing", "asset_id": ""}


def scene_checklist(
    settings: Settings, project: Project, document: StoryDocument | None
) -> list[dict]:
    """One row per scene: image, clip, voice, lip-sync, subtitles and blockers."""
    if document is None:
        return []
    by_scene: dict[str, list[dict]] = {}
    for asset in media_service.list_assets(settings, project.id):
        if asset.get("scene_id"):
            by_scene.setdefault(asset["scene_id"], []).append(asset)

    rows: list[dict] = []
    for order, scene in enumerate(document.scenes, start=1):
        scene_assets = by_scene.get(scene.id, [])
        image = _asset_state(scene_assets, ("scene_image",))
        clip = _asset_state(scene_assets, ("scene_clip", "scene_lipsync"))
        speech = speech_text(scene)
        voice = (
            _asset_state(scene_assets, ("narration", "voice_line"))
            if speech
            else {"status": "not_applicable", "asset_id": ""}
        )
        lipsync = (
            _asset_state(scene_assets, ("scene_lipsync",))
            if lip_sync_needed(scene)
            else {"status": "not_applicable", "asset_id": ""}
        )
        subtitle = _asset_state(scene_assets, ("subtitle",))
        blockers = [
            name
            for name, item in (("image", image), ("clip", clip), ("voice", voice))
            if item["status"] in {"missing", "stale"}
        ]
        rows.append(
            {
                "scene_id": scene.id,
                "order": order,
                "title": scene.title or scene.id,
                "image": image,
                "clip": clip,
                "voice": voice,
                "lipsync": lipsync,
                "subtitle": subtitle,
                "blockers": blockers,
            }
        )
    return rows
