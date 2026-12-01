"""Locks for assets that must not be replaced or deleted.

A lock is a (kind, target_id) pair:
- ``script``     target ``""``        the screenplay: story text, scenes, dialogue
- ``character``  target character id  the character fields and reference image
- ``image``      target scene id      scene images only
- ``clip``       target scene id      scene clips (and lip-synced clips)
- ``narration``  target scene id      narration audio
- ``soundtrack`` target ``""``        the music bed

``story`` is a legacy kind kept so older projects keep their lock; it behaves
like ``script``. A whole-scene lock no longer exists: each scene asset has its
own kind, so every lock can always be released from the asset that owns it.

Locking never hides or deletes anything: it only refuses changes. Everything is
local, in the project's SQLite database.
"""

from __future__ import annotations

from ..config import Settings
from ..database import get_db, utcnow

KINDS = {
    "script",
    "story",
    "character",
    "image",
    "clip",
    "narration",
    "soundtrack",
}


class LockedError(RuntimeError):
    """The requested asset is locked."""


def list_locks(settings: Settings, project_id: str) -> list[dict]:
    with get_db(settings) as conn:
        rows = conn.execute(
            "SELECT kind, target_id, created_at FROM asset_locks "
            "WHERE project_id = ? ORDER BY kind, target_id",
            (project_id,),
        ).fetchall()
    return [dict(row) for row in rows]


def is_locked(
    settings: Settings, project_id: str, kind: str, target_id: str = ""
) -> bool:
    with get_db(settings) as conn:
        row = conn.execute(
            "SELECT 1 FROM asset_locks WHERE project_id = ? AND kind = ? AND target_id = ?",
            (project_id, kind, target_id),
        ).fetchone()
    return row is not None


def set_lock(
    settings: Settings, project_id: str, kind: str, target_id: str, locked: bool
) -> dict:
    if kind not in KINDS:
        raise ValueError(f"Unknown lock kind: {kind}")
    with get_db(settings) as conn:
        if locked:
            conn.execute(
                "INSERT INTO asset_locks (project_id, kind, target_id, created_at) "
                "VALUES (?, ?, ?, ?) ON CONFLICT DO NOTHING",
                (project_id, kind, target_id, utcnow()),
            )
        else:
            conn.execute(
                "DELETE FROM asset_locks WHERE project_id = ? AND kind = ? AND target_id = ?",
                (project_id, kind, target_id),
            )
    return {"kind": kind, "target_id": target_id, "locked": locked}


def require_unlocked(
    settings: Settings, project_id: str, kind: str, target_id: str = "", detail: str = ""
) -> None:
    if is_locked(settings, project_id, kind, target_id):
        raise LockedError(detail or f"{kind} is locked. Unlock it to change it.")


def script_guard(
    settings: Settings, project_id: str, detail: str = ""
) -> None:
    """The screenplay is locked as a whole; a legacy ``story`` lock counts too."""
    require_unlocked(settings, project_id, "script", "", detail)
    require_unlocked(settings, project_id, "story", "", detail)



