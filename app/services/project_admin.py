"""Duplicate, back up, restore and size up projects.

A duplicate and a restored backup are new, independent projects: a fresh id and
folder, with the source's rows re-keyed. The source is never modified.

A backup is one ZIP holding `manifest.json` (the project row and its content
tables) and `files/…`, the project folder byte for byte. Importing it always
creates a new project, so a backup can never overwrite live work.
"""

from __future__ import annotations

import json
import shutil
import tempfile
import uuid
import zipfile
from datetime import datetime
from pathlib import Path, PurePosixPath

from ..config import Settings
from ..database import get_db, utcnow
from ..models.project import STAGES, Project
from . import project_store, storage

FORMAT = "ai-drama-studio-project"
FORMAT_VERSION = 1

# Content tables copied with a project. Job history, production runs, AI call
# logs and asset locks describe one machine's working session, not the work
# itself, so a copy starts without them.
CONTENT_TABLES = (
    "story_versions",
    "story_drafts",
    "media_assets",
    "project_settings",
    "dialogue_drafts",
    "chunk_overrides",
    "voice_profiles",
)

# Text is deflated; images, audio and video are already compressed.
_DEFLATE_SUFFIXES = {".json", ".txt", ".srt", ".vtt", ".md", ".csv"}

MAX_ARCHIVE_BYTES = 2 * 1024**3
MAX_MANIFEST_BYTES = 16 * 1024 * 1024
MAX_UNPACKED_BYTES = 4 * 1024**3

VIDEO_SUFFIXES = {".mp4", ".mov", ".webm", ".mkv", ".m4v"}
AUDIO_SUFFIXES = {".wav", ".mp3", ".m4a", ".aac", ".aiff", ".flac", ".ogg"}
IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp", ".gif"}


class ProjectAdminError(RuntimeError):
    """A copy, backup or import could not be completed."""


# --------------------------------------------------------------------------- #
# Rows
# --------------------------------------------------------------------------- #

def _table_columns(conn, table: str) -> list[str]:
    return [row[1] for row in conn.execute(f"PRAGMA table_info({table})")]


def _copy_rows(conn, table: str, source_id: str, target_id: str) -> int:
    """Copy one project's rows into another project, with fresh row ids."""
    columns = _table_columns(conn, table)
    rows = conn.execute(
        f"SELECT * FROM {table} WHERE project_id = ?", (source_id,)
    ).fetchall()
    names = ", ".join(columns)
    marks = ", ".join("?" for _ in columns)
    for row in rows:
        values = dict(row)
        values["project_id"] = target_id
        if "id" in values:
            values["id"] = str(uuid.uuid4())
        conn.execute(
            f"INSERT INTO {table} ({names}) VALUES ({marks})",
            [values[column] for column in columns],
        )
    return len(rows)


def _insert_rows(conn, table: str, target_id: str, rows) -> int:
    """Restore rows from a manifest; unknown keys are ignored, new ids assigned."""
    columns = _table_columns(conn, table)
    count = 0
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        values = {column: row[column] for column in columns if column in row}
        values["project_id"] = target_id
        if "id" in columns:
            values["id"] = str(uuid.uuid4())
        names = list(values)
        conn.execute(
            f"INSERT INTO {table} ({', '.join(names)}) "
            f"VALUES ({', '.join('?' for _ in names)})",
            [values[name] for name in names],
        )
        count += 1
    return count


def duplicate_project(
    settings: Settings, source: Project, title: str | None = None
) -> tuple[Project, dict]:
    """Copy a project's folder and records into a new, independent project."""
    title = (title or "").strip() or f"{source.title} (copy)"
    title = title[:120]
    new_id = str(uuid.uuid4())
    dir_name = storage.project_dir_name(title, new_id)
    source_root = storage.project_path(settings, source.dir_name)
    target_root = storage.project_path(settings, dir_name)
    if not source_root.is_dir():
        raise ProjectAdminError("The project folder is missing, so there is nothing to copy.")
    if target_root.exists():
        raise ProjectAdminError("A folder for the copy already exists.")
    try:
        shutil.copytree(source_root, target_root)
    except OSError as exc:
        raise ProjectAdminError(f"Could not copy the project folder: {exc}") from exc

    now = utcnow()
    try:
        with get_db(settings) as conn:
            conn.execute(
                """
                INSERT INTO projects (
                    id, title, idea, language, aspect_ratio, target_duration_sec,
                    style, audience, stage, archived, deleted_at, dir_name,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0, NULL, ?, ?, ?)
                """,
                (
                    new_id,
                    title,
                    source.idea,
                    source.language,
                    source.aspect_ratio,
                    source.target_duration_sec,
                    source.style,
                    source.audience,
                    source.stage,
                    dir_name,
                    now,
                    now,
                ),
            )
            counts = {
                table: _copy_rows(conn, table, source.id, new_id)
                for table in CONTENT_TABLES
            }
    except Exception as exc:  # noqa: BLE001 - roll the folder back, then explain
        shutil.rmtree(target_root, ignore_errors=True)
        raise ProjectAdminError(f"Could not copy the project records: {exc}") from exc
    return project_store.fetch_project(settings, new_id), counts


# --------------------------------------------------------------------------- #
# Backup
# --------------------------------------------------------------------------- #

def backup_manifest(settings: Settings, project: Project) -> dict:
    """The project row and every content table, as plain JSON data."""
    with get_db(settings) as conn:
        row = conn.execute("SELECT * FROM projects WHERE id = ?", (project.id,)).fetchone()
        if row is None:
            raise ProjectAdminError("Project not found.")
        tables = {
            table: [
                dict(entry)
                for entry in conn.execute(
                    f"SELECT * FROM {table} WHERE project_id = ?", (project.id,)
                )
            ]
            for table in CONTENT_TABLES
        }
    return {
        "format": FORMAT,
        "version": FORMAT_VERSION,
        "created_at": utcnow(),
        "project": dict(row),
        "tables": tables,
    }


def build_backup(settings: Settings, project: Project) -> tuple[Path, str]:
    """Write a ZIP for the project into a temp file; return (path, filename).

    The caller owns the temp file and should delete it after sending it.
    """
    manifest = backup_manifest(settings, project)
    root = storage.project_path(settings, project.dir_name)
    handle = tempfile.NamedTemporaryFile(
        prefix="ads-backup-", suffix=".zip", delete=False
    )
    handle.close()
    path = Path(handle.name)
    try:
        with zipfile.ZipFile(path, "w", allowZip64=True) as archive:
            archive.writestr(
                "manifest.json",
                json.dumps(manifest, ensure_ascii=False, indent=2),
                compress_type=zipfile.ZIP_DEFLATED,
            )
            if root.is_dir():
                for file in sorted(root.rglob("*")):
                    if not file.is_file() or file.is_symlink():
                        continue
                    relative = file.relative_to(root).as_posix()
                    compress = (
                        zipfile.ZIP_DEFLATED
                        if file.suffix.lower() in _DEFLATE_SUFFIXES
                        else zipfile.ZIP_STORED
                    )
                    archive.write(
                        file, f"files/{relative}", compress_type=compress
                    )
    except (OSError, zipfile.BadZipFile) as exc:
        path.unlink(missing_ok=True)
        raise ProjectAdminError(f"Could not write the backup: {exc}") from exc
    stamp = datetime.now().strftime("%Y%m%d-%H%M")
    name = f"{storage.slugify(project.title, 'project')}-{stamp}.zip"
    return path, name


# --------------------------------------------------------------------------- #
# Import
# --------------------------------------------------------------------------- #

def _member_relative(name: str) -> str:
    """A safe project-relative path for a `files/…` archive member."""
    if "\\" in name or not name.startswith("files/"):
        raise ProjectAdminError(
            f"Refusing a path outside the project folder: {name[:120]}"
        )
    path = PurePosixPath(name)
    if path.is_absolute():
        raise ProjectAdminError(
            f"Refusing an absolute path in the backup: {name[:120]}"
        )
    relative = path.relative_to("files")
    if not relative.parts or any(part in {"", ".", ".."} for part in relative.parts):
        raise ProjectAdminError(f"Refusing an unsafe path in the backup: {name[:120]}")
    return relative.as_posix()


def import_backup(settings: Settings, archive_path: Path) -> tuple[Project, dict]:
    """Create a new project from a backup ZIP. Never touches an existing one."""
    try:
        archive = zipfile.ZipFile(archive_path)
    except (zipfile.BadZipFile, OSError) as exc:
        raise ProjectAdminError("That file is not a readable ZIP archive.") from exc

    with archive:
        try:
            info = archive.getinfo("manifest.json")
        except KeyError:
            raise ProjectAdminError(
                "This ZIP is not an AI Drama Studio backup (no manifest.json)."
            ) from None
        if info.file_size > MAX_MANIFEST_BYTES:
            raise ProjectAdminError("The backup manifest is too large.")
        try:
            manifest = json.loads(archive.read(info).decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ProjectAdminError("The backup manifest is not readable JSON.") from exc
        if not isinstance(manifest, dict) or manifest.get("format") != FORMAT:
            raise ProjectAdminError("This ZIP is not an AI Drama Studio backup.")
        version = manifest.get("version")
        if version != FORMAT_VERSION:
            raise ProjectAdminError(
                f"Backup version {version} is not supported (this app reads "
                f"version {FORMAT_VERSION})."
            )
        source = manifest.get("project")
        if not isinstance(source, dict):
            raise ProjectAdminError("The backup has no project record.")
        tables = manifest.get("tables")
        if not isinstance(tables, dict):
            tables = {}

        title = str(source.get("title") or "Imported project").strip()[:120]
        title = title or "Imported project"
        new_id = str(uuid.uuid4())
        dir_name = storage.project_dir_name(title, new_id)
        target_root = storage.project_path(settings, dir_name)
        if target_root.exists():
            raise ProjectAdminError("A folder for the imported project already exists.")

        # Validate every member before writing anything to disk.
        files: list[tuple[zipfile.ZipInfo, str]] = []
        unpacked = 0
        for member in archive.infolist():
            if member.is_dir():
                continue
            if member.filename == "manifest.json":
                continue
            relative = _member_relative(member.filename)
            if (member.external_attr >> 16) & 0o170000 == 0o120000:
                raise ProjectAdminError(
                    "The backup contains a symbolic link; that is not allowed."
                )
            unpacked += member.file_size
            if member.file_size > MAX_UNPACKED_BYTES or unpacked > MAX_UNPACKED_BYTES:
                raise ProjectAdminError(
                    "The backup unpacks to more data than this app accepts."
                )
            files.append((member, relative))

        try:
            target_root.mkdir(parents=True, exist_ok=False)
            for sub in storage.PROJECT_SUBDIRS:
                (target_root / sub).mkdir(parents=True, exist_ok=True)
            for member, relative in files:
                destination = storage.ensure_within(target_root, target_root / relative)
                destination.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(member) as reader, destination.open("wb") as writer:
                    shutil.copyfileobj(reader, writer)
        except (OSError, zipfile.BadZipFile) as exc:
            shutil.rmtree(target_root, ignore_errors=True)
            raise ProjectAdminError(f"Could not unpack the backup: {exc}") from exc

        now = utcnow()
        stage = str(source.get("stage") or "DRAFT")
        if stage not in STAGES:
            stage = "DRAFT"
        try:
            duration = int(source.get("target_duration_sec") or 60)
        except (TypeError, ValueError):
            duration = 60
        try:
            with get_db(settings) as conn:
                conn.execute(
                    """
                    INSERT INTO projects (
                        id, title, idea, language, aspect_ratio,
                        target_duration_sec, style, audience, stage, archived,
                        deleted_at, dir_name, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0, NULL, ?, ?, ?)
                    """,
                    (
                        new_id,
                        title,
                        str(source.get("idea") or ""),
                        str(source.get("language") or "ne"),
                        str(source.get("aspect_ratio") or "9:16"),
                        max(10, min(600, duration)),
                        str(source.get("style") or "cinematic animated drama"),
                        str(source.get("audience") or ""),
                        stage,
                        dir_name,
                        str(source.get("created_at") or now),
                        now,
                    ),
                )
                counts = {
                    table: _insert_rows(conn, table, new_id, tables.get(table))
                    for table in CONTENT_TABLES
                }
        except Exception as exc:  # noqa: BLE001 - roll the folder back, then explain
            shutil.rmtree(target_root, ignore_errors=True)
            raise ProjectAdminError(
                f"Could not restore the project records: {exc}"
            ) from exc
    return project_store.fetch_project(settings, new_id), counts


# --------------------------------------------------------------------------- #
# Storage
# --------------------------------------------------------------------------- #

def _measure(root: Path) -> dict:
    """Bytes and file count in a folder, split by rough media kind."""
    sizes = {
        "bytes": 0,
        "files": 0,
        "video_bytes": 0,
        "audio_bytes": 0,
        "image_bytes": 0,
        "other_bytes": 0,
        "missing": not root.is_dir(),
    }
    if sizes["missing"]:
        return sizes
    for file in root.rglob("*"):
        try:
            if not file.is_file() or file.is_symlink():
                continue
            size = file.stat().st_size
        except OSError:
            continue
        sizes["bytes"] += size
        sizes["files"] += 1
        suffix = file.suffix.lower()
        if suffix in VIDEO_SUFFIXES:
            sizes["video_bytes"] += size
        elif suffix in AUDIO_SUFFIXES:
            sizes["audio_bytes"] += size
        elif suffix in IMAGE_SUFFIXES:
            sizes["image_bytes"] += size
        else:
            sizes["other_bytes"] += size
    return sizes


def storage_report(settings: Settings) -> dict:
    """Per-project disk use, the Trash and the free space left on the disk."""
    with get_db(settings) as conn:
        rows = conn.execute(
            "SELECT id, title, dir_name, stage, archived, deleted_at "
            "FROM projects ORDER BY updated_at DESC"
        ).fetchall()

    active: list[dict] = []
    trashed: list[dict] = []
    for row in rows:
        entry = {
            "id": row["id"],
            "title": row["title"],
            "dir_name": row["dir_name"],
            "stage": row["stage"],
            "archived": bool(row["archived"]),
            **_measure(settings.projects_dir / row["dir_name"]),
        }
        if row["deleted_at"]:
            trashed.append(entry)
        else:
            active.append(entry)

    trash_root = storage.trash_dir(settings)
    trash_total = _measure(trash_root)
    for entry in trashed:
        entry.update(_measure(trash_root / entry["dir_name"]))
    named = {entry["dir_name"] for entry in trashed}
    for folder in sorted(trash_root.iterdir()) if trash_root.is_dir() else []:
        if not folder.is_dir() or folder.name in named:
            continue
        trashed.append(
            {
                "id": "",
                "title": f"{folder.name} (no database record)",
                "dir_name": folder.name,
                "stage": "",
                "archived": False,
                **_measure(folder),
            }
        )

    projects_bytes = sum(entry["bytes"] for entry in active)
    try:
        usage = shutil.disk_usage(settings.data_dir)
        free_bytes, disk_bytes = usage.free, usage.total
    except OSError:
        free_bytes = disk_bytes = 0
    return {
        "data_dir": str(settings.data_dir),
        "projects_bytes": projects_bytes,
        "trash_bytes": trash_total["bytes"],
        "database_bytes": (
            settings.db_path.stat().st_size if settings.db_path.exists() else 0
        ),
        "free_bytes": free_bytes,
        "disk_bytes": disk_bytes,
        "projects": active,
        "trash": {
            "bytes": trash_total["bytes"],
            "files": trash_total["files"],
            "projects": trashed,
        },
    }
