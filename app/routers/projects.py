"""Project CRUD, duplication, backup and import."""

from __future__ import annotations

import tempfile
import uuid
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from starlette.background import BackgroundTask

from ..database import get_db, utcnow
from ..deps import get_settings
from ..config import Settings
from ..models.project import Project, ProjectCreate, ProjectUpdate, project_from_row
from ..services import production_service, project_admin, storage

router = APIRouter(prefix="/projects", tags=["projects"])


def _parse_id(project_id: str) -> str:
    try:
        return str(uuid.UUID(project_id))
    except ValueError:
        raise HTTPException(status_code=404, detail="Project not found") from None


def _fetch(settings: Settings, project_id: str):
    with get_db(settings) as conn:
        row = conn.execute("SELECT * FROM projects WHERE id = ?", (project_id,)).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="Project not found")
    return project_from_row(row)


@router.get("", response_model=list[Project])
def list_projects(
    include_archived: bool = False,
    settings: Settings = Depends(get_settings),
) -> list[Project]:
    query = "SELECT * FROM projects WHERE deleted_at IS NULL"
    if not include_archived:
        query += " AND archived = 0"
    query += " ORDER BY updated_at DESC"
    with get_db(settings) as conn:
        rows = conn.execute(query).fetchall()
    return [project_from_row(row) for row in rows]


@router.post("", response_model=Project, status_code=status.HTTP_201_CREATED)
def create_project(
    payload: ProjectCreate,
    settings: Settings = Depends(get_settings),
) -> Project:
    project_id = str(uuid.uuid4())
    dir_name = storage.project_dir_name(payload.title, project_id)
    now = utcnow()
    with get_db(settings) as conn:
        conn.execute(
            """
            INSERT INTO projects (
                id, title, idea, language, aspect_ratio, target_duration_sec,
                style, audience, stage, archived, dir_name, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'DRAFT', 0, ?, ?, ?)
            """,
            (
                project_id,
                payload.title,
                payload.idea,
                payload.language,
                payload.aspect_ratio,
                payload.target_duration_sec,
                payload.style,
                payload.audience,
                dir_name,
                now,
                now,
            ),
        )
    try:
        storage.ensure_project_dirs(settings, dir_name)
    except OSError as exc:
        # Roll back the row so the dashboard does not show a project with no folder.
        with get_db(settings) as conn:
            conn.execute("DELETE FROM projects WHERE id = ?", (project_id,))
        raise HTTPException(
            status_code=500, detail=f"Could not create the project folder: {exc}"
        ) from exc
    return _fetch(settings, project_id)


@router.get("/trash", response_model=list[dict])
def list_trash(settings: Settings = Depends(get_settings)) -> list[dict]:
    """Projects deleted recently; their folders wait in data/trash for restore."""
    with get_db(settings) as conn:
        rows = conn.execute(
            "SELECT id, title, dir_name, deleted_at FROM projects "
            "WHERE deleted_at IS NOT NULL ORDER BY deleted_at DESC"
        ).fetchall()
    return [dict(row) for row in rows]


class DuplicateRequest(BaseModel):
    # Empty means "<title> (copy)".
    title: str | None = Field(default=None, max_length=120)


@router.post("/import", response_model=Project, status_code=status.HTTP_201_CREATED)
async def import_project_backup(
    request: Request, settings: Settings = Depends(get_settings)
) -> Project:
    """Restore a backup ZIP as a new project; an existing project is never replaced."""
    handle = tempfile.NamedTemporaryFile(prefix="ads-import-", suffix=".zip", delete=False)
    path = Path(handle.name)
    size = 0
    try:
        with handle:
            async for chunk in request.stream():
                size += len(chunk)
                if size > project_admin.MAX_ARCHIVE_BYTES:
                    raise HTTPException(
                        status_code=413,
                        detail="That backup is larger than this app accepts.",
                    )
                handle.write(chunk)
        if size == 0:
            raise HTTPException(status_code=400, detail="Empty upload.")
        try:
            project, _counts = project_admin.import_backup(settings, path)
        except project_admin.ProjectAdminError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    finally:
        path.unlink(missing_ok=True)
    return project


@router.get("/{project_id}", response_model=Project)
def get_project(project_id: str, settings: Settings = Depends(get_settings)) -> Project:
    return _fetch(settings, _parse_id(project_id))


@router.post(
    "/{project_id}/duplicate", response_model=Project, status_code=status.HTTP_201_CREATED
)
def duplicate_project(
    project_id: str,
    payload: DuplicateRequest | None = None,
    settings: Settings = Depends(get_settings),
) -> Project:
    """Copy the story, media, dialogue notes and voices into a new project."""
    project = _fetch(settings, _parse_id(project_id))
    title = (payload.title if payload else None) or None
    try:
        copied, _counts = project_admin.duplicate_project(settings, project, title)
    except project_admin.ProjectAdminError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return copied


@router.get("/{project_id}/backup")
def backup_project(
    project_id: str, settings: Settings = Depends(get_settings)
) -> FileResponse:
    """Download one ZIP with the project's records and every file in its folder."""
    project = _fetch(settings, _parse_id(project_id))
    try:
        path, filename = project_admin.build_backup(settings, project)
    except project_admin.ProjectAdminError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return FileResponse(
        path,
        media_type="application/zip",
        filename=filename,
        background=BackgroundTask(path.unlink, missing_ok=True),
    )


@router.patch("/{project_id}", response_model=Project)
def update_project(
    project_id: str,
    payload: ProjectUpdate,
    settings: Settings = Depends(get_settings),
) -> Project:
    project_id = _parse_id(project_id)
    _fetch(settings, project_id)

    changes = payload.model_dump(exclude_unset=True, exclude_none=True)
    if not changes:
        return _fetch(settings, project_id)

    if "archived" in changes:
        changes["archived"] = 1 if changes["archived"] else 0
    changes["updated_at"] = utcnow()

    assignments = ", ".join(f"{column} = ?" for column in changes)
    values = list(changes.values()) + [project_id]
    with get_db(settings) as conn:
        conn.execute(f"UPDATE projects SET {assignments} WHERE id = ?", values)
    updated = _fetch(settings, project_id)
    if "style" in changes or "aspect_ratio" in changes:
        # A new look stales only what was drawn: story, voice and subtitles stay.
        production_service.invalidate_style(settings, updated)
    return updated


@router.post("/{project_id}/restore", response_model=dict)
def restore_project(project_id: str, settings: Settings = Depends(get_settings)) -> dict:
    project = _fetch(settings, _parse_id(project_id))
    restored = storage.restore_project_dir(settings, project.dir_name)
    with get_db(settings) as conn:
        conn.execute(
            "UPDATE projects SET deleted_at = NULL, updated_at = ? WHERE id = ?",
            (utcnow(), project.id),
        )
    return {"id": project.id, "restored_files": restored}


@router.delete("/{project_id}/permanent", status_code=status.HTTP_204_NO_CONTENT)
def purge_project(project_id: str, settings: Settings = Depends(get_settings)) -> Response:
    """Remove a trashed project for good: folder, database row and AI call log."""
    project = _fetch(settings, _parse_id(project_id))
    storage.purge_project_dir(settings, project.dir_name)
    storage.delete_project_dir(settings, project.dir_name)
    with get_db(settings) as conn:
        conn.execute("DELETE FROM ai_calls WHERE project_id = ?", (project.id,))
        conn.execute("DELETE FROM projects WHERE id = ?", (project.id,))
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.delete("/{project_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_project(project_id: str, settings: Settings = Depends(get_settings)) -> Response:
    """Move the project to the trash. Restorable; purge to delete for good."""
    project = _fetch(settings, _parse_id(project_id))
    try:
        storage.move_project_to_trash(settings, project.dir_name)
    except storage.UnsafePathError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    with get_db(settings) as conn:
        conn.execute(
            "UPDATE projects SET deleted_at = ?, updated_at = ? WHERE id = ?",
            (utcnow(), utcnow(), project.id),
        )
    return Response(status_code=status.HTTP_204_NO_CONTENT)
