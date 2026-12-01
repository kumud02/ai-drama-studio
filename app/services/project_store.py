"""Project lookups shared by routers (404 handling in one place)."""

from __future__ import annotations

import uuid

from ..config import Settings
from ..database import get_db, utcnow
from ..models.project import Project, project_from_row


class ProjectNotFound(LookupError):
    """Raised when a project id is unknown or malformed."""


def parse_project_id(project_id: str) -> str:
    try:
        return str(uuid.UUID(project_id))
    except ValueError:
        raise ProjectNotFound(project_id) from None


def fetch_project(settings: Settings, project_id: str) -> Project:
    project_id = parse_project_id(project_id)
    with get_db(settings) as conn:
        row = conn.execute("SELECT * FROM projects WHERE id = ?", (project_id,)).fetchone()
    if row is None:
        raise ProjectNotFound(project_id)
    return project_from_row(row)


def touch_project(settings: Settings, project_id: str, stage: str | None = None) -> None:
    """Bump updated_at, and optionally move to a later stage."""
    with get_db(settings) as conn:
        if stage is None:
            conn.execute("UPDATE projects SET updated_at = ? WHERE id = ?", (utcnow(), project_id))
        else:
            conn.execute(
                "UPDATE projects SET updated_at = ?, stage = ? WHERE id = ?",
                (utcnow(), stage, project_id),
            )
