"""Stored spoken-text drafts, kept honest against the current screenplay.

A draft belongs to a scene line by position, so the screenplay can move under it.
`reconcile` clears a proposal whose line text changed (status `stale`) and
deletes drafts whose line no longer exists, so an old proposal is never shown
beside — or voiced over — a different line. `accepted_texts` is the only way
speech synthesis reads a draft: an accepted text is used only while the approved
line is still exactly the one it was accepted for.
"""

from __future__ import annotations

from ..config import Settings
from ..database import get_db, utcnow
from ..models.story import Scene, StoryDocument


def _current_texts(document: StoryDocument | None) -> dict[tuple[str, int], str]:
    current: dict[tuple[str, int], str] = {}
    if document is None:
        return current
    for scene in document.scenes:
        for index, line in enumerate(scene.dialogue):
            current[(scene.id, index)] = (line.text or "").strip()
    return current


def reconcile(
    settings: Settings, project_id: str, document: StoryDocument | None
) -> dict:
    """Drop or clear drafts the screenplay no longer matches.

    Returns counts so a caller (or a test) can see what happened. Empty
    proposals are kept when the line is unchanged; only mismatches are cleared.
    """
    current = _current_texts(document)
    now = utcnow()
    removed = 0
    cleared = 0
    with get_db(settings) as conn:
        rows = conn.execute(
            "SELECT scene_id, line_index, original_text, status FROM dialogue_drafts "
            "WHERE project_id = ?",
            (project_id,),
        ).fetchall()
        for row in rows:
            key = (row["scene_id"], int(row["line_index"]))
            if key not in current:
                conn.execute(
                    "DELETE FROM dialogue_drafts WHERE project_id = ? "
                    "AND scene_id = ? AND line_index = ?",
                    (project_id, row["scene_id"], int(row["line_index"])),
                )
                removed += 1
                continue
            if (row["original_text"] or "").strip() != current[key]:
                conn.execute(
                    "UPDATE dialogue_drafts SET status = 'stale', naturalized_text = '', "
                    "flags = '[]', error = '', updated_at = ? "
                    "WHERE project_id = ? AND scene_id = ? AND line_index = ?",
                    (now, project_id, row["scene_id"], int(row["line_index"])),
                )
                if row["status"] != "stale":
                    cleared += 1
    return {"cleared": cleared, "removed": removed}


def accepted_texts(
    settings: Settings, project_id: str, scene: Scene | None
) -> dict[int, str]:
    """Accepted spoken text per line index, only where the line still matches."""
    if scene is None or not scene.dialogue:
        return {}
    with get_db(settings) as conn:
        rows = conn.execute(
            "SELECT line_index, original_text, naturalized_text FROM dialogue_drafts "
            "WHERE project_id = ? AND scene_id = ? AND status = 'accepted'",
            (project_id, scene.id),
        ).fetchall()
    texts: dict[int, str] = {}
    for row in rows:
        index = int(row["line_index"])
        text = (row["naturalized_text"] or "").strip()
        if not text or index < 0 or index >= len(scene.dialogue):
            continue
        if (row["original_text"] or "").strip() != (scene.dialogue[index].text or "").strip():
            continue
        texts[index] = text
    return texts
