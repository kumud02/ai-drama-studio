"""Log of every model call, so the UI can show what the AI actually answered."""

from __future__ import annotations

import sqlite3
import uuid

from ..config import Settings
from ..database import get_db, utcnow

_CREATE = """
CREATE TABLE IF NOT EXISTS ai_calls (
    id          TEXT PRIMARY KEY,
    project_id  TEXT,
    kind        TEXT NOT NULL,
    provider    TEXT NOT NULL DEFAULT '',
    model       TEXT NOT NULL DEFAULT '',
    request     TEXT NOT NULL DEFAULT '',
    response    TEXT NOT NULL DEFAULT '',
    duration_ms INTEGER NOT NULL DEFAULT 0,
    error       TEXT NOT NULL DEFAULT '',
    created_at  TEXT NOT NULL
)
"""

_ENSURED: set[str] = set()


def _ensure(conn) -> None:
    """Work even on a database created before the AI log existed."""
    key = str(conn.execute("PRAGMA database_list").fetchone()[2])
    if key in _ENSURED:
        return
    conn.execute(_CREATE)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_ai_calls_created_at ON ai_calls (created_at DESC)")
    _ENSURED.add(key)


def record(
    settings: Settings,
    *,
    project_id: str | None,
    kind: str,
    provider: str,
    model: str,
    request: str,
    response: str = "",
    error: str = "",
    duration_ms: int = 0,
) -> str:
    call_id = str(uuid.uuid4())
    try:
        with get_db(settings) as conn:
            _ensure(conn)
            conn.execute(
                """
                INSERT INTO ai_calls
                    (id, project_id, kind, provider, model, request, response,
                     duration_ms, error, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    call_id,
                    project_id,
                    kind,
                    provider,
                    model,
                    request,
                    response,
                    duration_ms,
                    error,
                    utcnow(),
                ),
            )
    except sqlite3.Error:
        # Logging must never break a generation.
        return ""
    return call_id


def list_calls(
    settings: Settings, project_id: str | None = None, limit: int = 50
) -> list[dict]:
    limit = max(1, min(int(limit), 200))
    query = "SELECT * FROM ai_calls"
    params: list = []
    if project_id:
        query += " WHERE project_id = ?"
        params.append(project_id)
    query += " ORDER BY created_at DESC LIMIT ?"
    params.append(limit)
    with get_db(settings) as conn:
        _ensure(conn)
        rows = conn.execute(query, params).fetchall()
    return [
        {
            "id": row["id"],
            "project_id": row["project_id"],
            "kind": row["kind"],
            "provider": row["provider"],
            "model": row["model"],
            "request": row["request"],
            "response": row["response"],
            "duration_ms": row["duration_ms"],
            "error": row["error"],
            "created_at": row["created_at"],
        }
        for row in rows
    ]


def clear(settings: Settings, project_id: str | None = None) -> int:
    with get_db(settings) as conn:
        _ensure(conn)
        if project_id:
            cursor = conn.execute("DELETE FROM ai_calls WHERE project_id = ?", (project_id,))
        else:
            cursor = conn.execute("DELETE FROM ai_calls")
    return cursor.rowcount
