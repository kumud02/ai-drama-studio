"""Small per-project preferences (pause profile, chunk size).

Kept in SQLite beside the project so a setting survives restarts and applies to
every scene without touching the story or the project row.
"""

from __future__ import annotations

from ..config import Settings
from ..database import get_db, utcnow

DEFAULTS: dict[str, int] = {
    # Silence inserted between TTS chunks inside one line.
    "pause_chunk_ms": 220,
    # Silence between dialogue lines when takes are laid out on the timeline.
    "pause_line_ms": 300,
    # Longest text sent to the engine in one chunk.
    "chunk_chars": 180,
    # Optional finish on the assembled scene track, off until reviewed.
    "normalize_scene_audio": 0,
}


def get_int(settings: Settings, project_id: str, key: str) -> int:
    default = DEFAULTS.get(key, 0)
    with get_db(settings) as conn:
        row = conn.execute(
            "SELECT value FROM project_settings WHERE project_id = ? AND key = ?",
            (project_id, key),
        ).fetchone()
    if row is None:
        return default
    try:
        return int(float(row["value"]))
    except (TypeError, ValueError):
        return default


def values(settings: Settings, project_id: str) -> dict[str, int]:
    result = dict(DEFAULTS)
    with get_db(settings) as conn:
        rows = conn.execute(
            "SELECT key, value FROM project_settings WHERE project_id = ?", (project_id,)
        ).fetchall()
    for row in rows:
        if row["key"] in result:
            try:
                result[row["key"]] = int(float(row["value"]))
            except (TypeError, ValueError):
                continue
    return result


def set_many(settings: Settings, project_id: str, updates: dict[str, int]) -> dict[str, int]:
    now = utcnow()
    with get_db(settings) as conn:
        for key, value in updates.items():
            if key not in DEFAULTS:
                continue
            conn.execute(
                "INSERT INTO project_settings (project_id, key, value, updated_at) "
                "VALUES (?, ?, ?, ?) "
                "ON CONFLICT (project_id, key) DO UPDATE SET "
                "value = excluded.value, updated_at = excluded.updated_at",
                (project_id, key, str(int(value)), now),
            )
    return values(settings, project_id)
