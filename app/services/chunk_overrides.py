"""Audio-only text edits for one TTS chunk.

A chunk edit exists only while the chunk it was made from still exists: each row
stores the prepared chunk text it replaces (`base_text`). If the line or chunk
size changes, the base no longer matches and the edit is ignored — it can never
be spoken for different dialogue. The approved line, screenplay and subtitles
are never modified.
"""

from __future__ import annotations

from ..config import Settings
from ..database import get_db, utcnow


def for_line(
    settings: Settings, project_id: str, scene_id: str, line_index: int
) -> dict[int, dict]:
    with get_db(settings) as conn:
        rows = conn.execute(
            "SELECT * FROM chunk_overrides WHERE project_id = ? AND scene_id = ? "
            "AND line_index = ? ORDER BY chunk_index",
            (project_id, scene_id, line_index),
        ).fetchall()
    return {int(row["chunk_index"]): dict(row) for row in rows}


def set_text(
    settings: Settings,
    project_id: str,
    scene_id: str,
    line_index: int,
    chunk_index: int,
    base_text: str,
    text: str,
) -> dict:
    now = utcnow()
    with get_db(settings) as conn:
        conn.execute(
            "INSERT INTO chunk_overrides (project_id, scene_id, line_index, chunk_index, "
            "base_text, text, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT (project_id, scene_id, line_index, chunk_index) DO UPDATE SET "
            "base_text = excluded.base_text, text = excluded.text, "
            "updated_at = excluded.updated_at",
            (project_id, scene_id, line_index, chunk_index, base_text, text, now, now),
        )
    return {
        "scene_id": scene_id,
        "line_index": line_index,
        "chunk_index": chunk_index,
        "base_text": base_text,
        "text": text,
        "updated_at": now,
    }


def clear(
    settings: Settings,
    project_id: str,
    scene_id: str,
    line_index: int,
    chunk_index: int,
) -> None:
    with get_db(settings) as conn:
        conn.execute(
            "DELETE FROM chunk_overrides WHERE project_id = ? AND scene_id = ? "
            "AND line_index = ? AND chunk_index = ?",
            (project_id, scene_id, line_index, chunk_index),
        )


def apply(chunks: list[dict], overrides: dict[int, dict]) -> list[dict]:
    """Replace chunk text with its saved edit when the edit still applies.

    Chunks keep `base_text` (the prepared text) so a later save can prove which
    chunk it was made from, and `edited` so the UI can mark it.
    """
    result: list[dict] = []
    for position, chunk in enumerate(chunks):
        item = dict(chunk)
        row = overrides.get(position)
        base = str(item.get("text") or "")
        if row is not None and (row.get("base_text") or "") == base:
            item["base_text"] = base
            item["text"] = row["text"]
            item["edited"] = True
        result.append(item)
    return result
