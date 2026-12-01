"""Per-project generation defaults and per-scene overrides.

The values live in `project_settings` rather than the story, so changing an engine never edits the screenplay and never marks a script
version. A scene override wins over the project default; an empty value falls back to the
default, then to the model recommended for that task on this Mac.
"""

from __future__ import annotations

from ..config import Settings
from ..database import get_db, utcnow

FIELDS = (
    "image_provider",
    "image_model",
    "video_provider",
    "voice_provider",
)
DEFAULT_PREFIX = "generation.default."
SCENE_PREFIX = "generation.scene."


def _empty_scene() -> dict[str, str]:
    return {field: "" for field in FIELDS}


def get_all(settings: Settings, project_id: str) -> dict:
    defaults = {field: "" for field in FIELDS}
    scenes: dict[str, dict[str, str]] = {}
    with get_db(settings) as conn:
        rows = conn.execute(
            "SELECT key, value FROM project_settings "
            "WHERE project_id = ? AND key LIKE 'generation.%'",
            (project_id,),
        ).fetchall()
    for row in rows:
        key = row["key"]
        value = row["value"] or ""
        if key.startswith(DEFAULT_PREFIX):
            field = key[len(DEFAULT_PREFIX) :]
            if field in defaults:
                defaults[field] = value
            continue
        if not key.startswith(SCENE_PREFIX):
            continue
        rest = key[len(SCENE_PREFIX) :]
        scene_id, _, field = rest.rpartition(".")
        if not scene_id or field not in FIELDS:
            continue
        scenes.setdefault(scene_id, _empty_scene())[field] = value
    return {"defaults": defaults, "scenes": scenes}


def set_all(
    settings: Settings,
    project_id: str,
    *,
    defaults: dict[str, str] | None = None,
    scenes: dict[str, dict[str, str]] | None = None,
) -> dict:
    """Write only the supplied fields; an empty value removes the key."""
    now = utcnow()
    with get_db(settings) as conn:
        if defaults is not None:
            for field in FIELDS:
                if field not in defaults:
                    continue
                key = f"{DEFAULT_PREFIX}{field}"
                value = str(defaults[field] or "").strip()
                if value:
                    conn.execute(
                        "INSERT INTO project_settings (project_id, key, value, updated_at) "
                        "VALUES (?, ?, ?, ?) "
                        "ON CONFLICT (project_id, key) DO UPDATE SET "
                        "value = excluded.value, updated_at = excluded.updated_at",
                        (project_id, key, value, now),
                    )
                else:
                    conn.execute(
                        "DELETE FROM project_settings WHERE project_id = ? AND key = ?",
                        (project_id, key),
                    )
        if scenes is not None:
            for scene_id, choice in scenes.items():
                scene_id = str(scene_id or "").strip()
                if not scene_id:
                    continue
                for field in FIELDS:
                    if field not in choice:
                        continue
                    key = f"{SCENE_PREFIX}{scene_id}.{field}"
                    value = str(choice[field] or "").strip()
                    if value:
                        conn.execute(
                            "INSERT INTO project_settings (project_id, key, value, updated_at) "
                            "VALUES (?, ?, ?, ?) "
                            "ON CONFLICT (project_id, key) DO UPDATE SET "
                            "value = excluded.value, updated_at = excluded.updated_at",
                            (project_id, key, value, now),
                        )
                    else:
                        conn.execute(
                            "DELETE FROM project_settings WHERE project_id = ? AND key = ?",
                            (project_id, key),
                        )
    return get_all(settings, project_id)


def resolve(settings: Settings, project_id: str, scene_id: str = "") -> dict[str, str]:
    """The effective engine choice for one scene (or the project defaults)."""
    data = get_all(settings, project_id)
    chosen = dict(data["defaults"])
    if scene_id:
        for field, value in (data["scenes"].get(scene_id) or {}).items():
            if value:
                chosen[field] = value
    return chosen
