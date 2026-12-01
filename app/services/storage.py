"""Project folder handling.

Rules:
- Folder names are built from a sanitized title plus a short id and never change
  afterwards, so asset paths stay stable when a project is renamed.
- Every resolved path is checked to stay inside `data/projects`.
"""

from __future__ import annotations

import re
import shutil
from pathlib import Path

from ..config import Settings

PROJECT_SUBDIRS = (
    "story",
    "characters",
    "characters/references",
    "scenes",
    "audio",
    "audio/music",
    "audio/narration",
    "exports",
)

_UNSAFE_CHARS = re.compile(r"[^a-z0-9]+")


class UnsafePathError(ValueError):
    """Raised when a path would escape the project data directory."""


def slugify(text: str, fallback: str = "project") -> str:
    """Turn a user title into a safe, lowercase folder fragment.

    Non-latin titles (e.g. Nepali) simply fall back to `fallback`; the project
    id always keeps folders unique.
    """
    slug = _UNSAFE_CHARS.sub("-", text.lower()).strip("-")
    slug = slug[:40].rstrip("-")
    return slug or fallback


def project_dir_name(title: str, project_id: str) -> str:
    return f"{slugify(title)}-{project_id.split('-')[0]}"


def ensure_within(root: Path, candidate: Path) -> Path:
    """Resolve `candidate` and confirm it lives inside `root`."""
    root = root.resolve()
    resolved = candidate.resolve()
    if resolved != root and root not in resolved.parents:
        raise UnsafePathError(f"Path escapes {root}: {resolved}")
    return resolved


def project_path(settings: Settings, dir_name: str) -> Path:
    return ensure_within(settings.projects_dir, settings.projects_dir / dir_name)


def ensure_project_dirs(settings: Settings, dir_name: str) -> Path:
    path = project_path(settings, dir_name)
    for sub in PROJECT_SUBDIRS:
        (path / sub).mkdir(parents=True, exist_ok=True)
    return path


def delete_project_dir(settings: Settings, dir_name: str) -> None:
    path = project_path(settings, dir_name)
    if path.is_dir():
        shutil.rmtree(path)


def trash_dir(settings: Settings) -> Path:
    path = settings.data_dir / "trash"
    path.mkdir(parents=True, exist_ok=True)
    return path


def move_project_to_trash(settings: Settings, dir_name: str) -> Path:
    """Move a project folder into data/trash instead of deleting it."""
    source = project_path(settings, dir_name)
    target = ensure_within(trash_dir(settings), trash_dir(settings) / dir_name)
    if not source.is_dir():
        return target
    if target.exists():
        shutil.rmtree(target)
    shutil.move(str(source), str(target))
    return target


def restore_project_dir(settings: Settings, dir_name: str) -> bool:
    """Move a trashed project folder back; True when something was restored."""
    source = ensure_within(trash_dir(settings), trash_dir(settings) / dir_name)
    target = project_path(settings, dir_name)
    if not source.is_dir():
        return False
    if target.exists():
        shutil.rmtree(target)
    shutil.move(str(source), str(target))
    return True


def purge_project_dir(settings: Settings, dir_name: str) -> None:
    target = ensure_within(trash_dir(settings), trash_dir(settings) / dir_name)
    if target.is_dir():
        shutil.rmtree(target)
