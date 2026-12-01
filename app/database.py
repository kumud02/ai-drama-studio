"""SQLite storage for project metadata and workflow status.

Only small text/JSON data lives here. Images, audio, clips and exports are
ordinary files inside each project folder.
"""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator

from .config import Settings

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS projects (
    id                  TEXT PRIMARY KEY,
    title               TEXT NOT NULL,
    idea                TEXT NOT NULL DEFAULT '',
    language            TEXT NOT NULL DEFAULT 'ne',
    aspect_ratio        TEXT NOT NULL DEFAULT '9:16',
    target_duration_sec INTEGER NOT NULL DEFAULT 60,
    style               TEXT NOT NULL DEFAULT 'cinematic animated drama',
    audience            TEXT NOT NULL DEFAULT '',
    stage               TEXT NOT NULL DEFAULT 'DRAFT',
    archived            INTEGER NOT NULL DEFAULT 0,
    deleted_at          TEXT,
    dir_name            TEXT NOT NULL,
    created_at          TEXT NOT NULL,
    updated_at          TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_projects_updated_at ON projects (updated_at DESC);

CREATE TABLE IF NOT EXISTS story_versions (
    id           TEXT PRIMARY KEY,
    project_id   TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    version      INTEGER NOT NULL,
    provider     TEXT NOT NULL,
    model        TEXT NOT NULL,
    status       TEXT NOT NULL DEFAULT 'generated',
    note         TEXT NOT NULL DEFAULT '',
    prompt       TEXT NOT NULL DEFAULT '',
    content      TEXT NOT NULL,
    raw_response TEXT NOT NULL DEFAULT '',
    created_at   TEXT NOT NULL,
    UNIQUE (project_id, version)
);

CREATE TABLE IF NOT EXISTS generation_jobs (
    id         TEXT PRIMARY KEY,
    project_id TEXT,
    kind       TEXT NOT NULL,
    status     TEXT NOT NULL DEFAULT 'queued',
    message    TEXT NOT NULL DEFAULT '',
    error      TEXT NOT NULL DEFAULT '',
    result     TEXT NOT NULL DEFAULT '',
    progress_done  INTEGER NOT NULL DEFAULT 0,
    progress_total INTEGER NOT NULL DEFAULT 0,
    progress_note  TEXT NOT NULL DEFAULT '',
    started_at  TEXT NOT NULL DEFAULT '',
    finished_at TEXT NOT NULL DEFAULT '',
    duration_ms INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_jobs_created_at ON generation_jobs (created_at DESC);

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
);

CREATE INDEX IF NOT EXISTS idx_ai_calls_created_at ON ai_calls (created_at DESC);


CREATE TABLE IF NOT EXISTS media_assets (
    id           TEXT PRIMARY KEY,
    project_id   TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    scene_id     TEXT,
    character_id TEXT,
    asset_type   TEXT NOT NULL,
    file_path    TEXT NOT NULL,
    provider     TEXT NOT NULL DEFAULT 'mock',
    model        TEXT NOT NULL DEFAULT '',
    prompt       TEXT NOT NULL DEFAULT '',
    settings     TEXT NOT NULL DEFAULT '{}',
    status       TEXT NOT NULL DEFAULT 'ready',
    error        TEXT NOT NULL DEFAULT '',
    width        INTEGER,
    height       INTEGER,
    duration_sec REAL,
    created_at   TEXT NOT NULL,
    updated_at   TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_media_project ON media_assets (project_id, asset_type);
CREATE INDEX IF NOT EXISTS idx_media_scene ON media_assets (project_id, scene_id);

-- One saved VoiceStudio voice per character: the character keeps this voice
-- across every scene and every regeneration.
CREATE TABLE IF NOT EXISTS project_settings (
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    key        TEXT NOT NULL,
    value      TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL,
    PRIMARY KEY (project_id, key)
);

-- The latest unsaved editor state. Saving a story version clears this row, so
-- autosave can protect typing without creating a version per keystroke.
CREATE TABLE IF NOT EXISTS story_drafts (
    project_id TEXT PRIMARY KEY REFERENCES projects(id) ON DELETE CASCADE,
    content    TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS dialogue_drafts (
    project_id       TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    scene_id         TEXT NOT NULL,
    line_index       INTEGER NOT NULL,
    original_text    TEXT NOT NULL DEFAULT '',
    naturalized_text TEXT NOT NULL DEFAULT '',
    status           TEXT NOT NULL DEFAULT 'pending',
    flags            TEXT NOT NULL DEFAULT '[]',
    emotion          TEXT NOT NULL DEFAULT '',
    provider         TEXT NOT NULL DEFAULT '',
    model            TEXT NOT NULL DEFAULT '',
    error            TEXT NOT NULL DEFAULT '',
    created_at       TEXT NOT NULL,
    updated_at       TEXT NOT NULL,
    PRIMARY KEY (project_id, scene_id, line_index)
);

CREATE INDEX IF NOT EXISTS idx_dialogue_scene
    ON dialogue_drafts (project_id, scene_id);

-- Audio-only chunk text edits. `base_text` is the prepared chunk the edit was
-- made from; the edit is ignored once that chunk no longer exists.
CREATE TABLE IF NOT EXISTS chunk_overrides (
    project_id  TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    scene_id    TEXT NOT NULL,
    line_index  INTEGER NOT NULL,
    chunk_index INTEGER NOT NULL,
    base_text   TEXT NOT NULL,
    text        TEXT NOT NULL,
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL,
    PRIMARY KEY (project_id, scene_id, line_index, chunk_index)
);

CREATE INDEX IF NOT EXISTS idx_chunk_overrides_line
    ON chunk_overrides (project_id, scene_id, line_index);

CREATE TABLE IF NOT EXISTS voice_profiles (
    project_id    TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    character_id  TEXT NOT NULL,
    provider      TEXT NOT NULL DEFAULT 'voicestudio',
    voice_id      TEXT NOT NULL,
    voice_name    TEXT NOT NULL DEFAULT '',
    language      TEXT NOT NULL DEFAULT '',
    description   TEXT NOT NULL DEFAULT '',
    instruct      TEXT NOT NULL DEFAULT '',
    emotion       TEXT NOT NULL DEFAULT 'neutral',
    speed         REAL NOT NULL DEFAULT 1.0,
    reference_path TEXT NOT NULL DEFAULT '',
    created_at    TEXT NOT NULL,
    updated_at    TEXT NOT NULL,
    PRIMARY KEY (project_id, character_id)
);

-- Locked assets are never replaced or deleted until unlocked.
CREATE TABLE IF NOT EXISTS asset_locks (
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    kind       TEXT NOT NULL,
    target_id  TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    PRIMARY KEY (project_id, kind, target_id)
);

-- One row per full-production run: its cursor, options and readable run log.
CREATE TABLE IF NOT EXISTS production_runs (
    id          TEXT PRIMARY KEY,
    project_id  TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    status      TEXT NOT NULL DEFAULT 'running',
    stage       TEXT NOT NULL DEFAULT '',
    options     TEXT NOT NULL DEFAULT '{}',
    log         TEXT NOT NULL DEFAULT '[]',
    result      TEXT NOT NULL DEFAULT '{}',
    error       TEXT NOT NULL DEFAULT '',
    job_id      TEXT NOT NULL DEFAULT '',
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL,
    finished_at TEXT NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_runs_project ON production_runs (project_id, created_at);
"""

# Ordered schema history. Append only: add new entries at the end;
# LATEST_SCHEMA_VERSION follows the list. PRAGMA user_version records the last
# applied entry, so each migration runs once per database. Entries 1-4 predate
# version tracking, so they use idempotent checks and also repair older
# databases in place.


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}


def _add_column(conn: sqlite3.Connection, table: str, column: str, ddl: str) -> None:
    if column not in _columns(conn, table):
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")


def _migrate_base_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)


def _migrate_retire_scene_locks(conn: sqlite3.Connection) -> None:
    # The whole-scene lock kind is retired: drop any rows it left behind so no
    # project keeps an invisible lock that nothing can release.
    conn.execute("DELETE FROM asset_locks WHERE kind = 'scene'")


def _migrate_project_deleted_at(conn: sqlite3.Connection) -> None:
    _add_column(conn, "projects", "deleted_at", "TEXT")


def _migrate_job_progress(conn: sqlite3.Connection) -> None:
    for column, ddl in (
        ("progress_done", "INTEGER NOT NULL DEFAULT 0"),
        ("progress_total", "INTEGER NOT NULL DEFAULT 0"),
        ("progress_note", "TEXT NOT NULL DEFAULT ''"),
        ("started_at", "TEXT NOT NULL DEFAULT ''"),
        ("finished_at", "TEXT NOT NULL DEFAULT ''"),
        ("duration_ms", "INTEGER NOT NULL DEFAULT 0"),
    ):
        _add_column(conn, "generation_jobs", column, ddl)


def _migrate_model_benchmarks(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS model_benchmarks (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            model_id    TEXT NOT NULL,
            variant     TEXT NOT NULL DEFAULT '',
            kind        TEXT NOT NULL,
            width       INTEGER NOT NULL DEFAULT 0,
            height      INTEGER NOT NULL DEFAULT 0,
            frames      INTEGER NOT NULL DEFAULT 0,
            duration_ms INTEGER NOT NULL DEFAULT 0,
            created_at  TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_model_benchmarks_model
            ON model_benchmarks (model_id, kind);
        """
    )


def _migrate_drop_meta_version(conn: sqlite3.Connection) -> None:
    # The old version row was inserted with ON CONFLICT DO NOTHING, so it never
    # advanced; PRAGMA user_version is the source of truth now.
    conn.execute("DELETE FROM meta WHERE key = 'schema_version'")


MIGRATIONS = [
    (1, "base schema", _migrate_base_schema),
    (2, "retire scene-wide locks", _migrate_retire_scene_locks),
    (3, "projects.deleted_at", _migrate_project_deleted_at),
    (4, "job progress columns", _migrate_job_progress),
    (5, "drop the stale meta version row", _migrate_drop_meta_version),
    (6, "local model benchmarks", _migrate_model_benchmarks),
]

LATEST_SCHEMA_VERSION = MIGRATIONS[-1][0]


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def connect(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    return conn


def init_db(settings: Settings) -> None:
    """Create or upgrade the database, applying only migrations newer than it."""
    with connect(settings.db_path) as conn:
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        if version > LATEST_SCHEMA_VERSION:
            raise RuntimeError(
                f"Database schema version {version} is newer than this app supports "
                f"({LATEST_SCHEMA_VERSION}). Update the app before opening this data folder."
            )
        for number, _name, migrate in MIGRATIONS:
            if number <= version:
                continue
            migrate(conn)
            # One commit per step: a failed migration leaves the database on the
            # last version that fully applied.
            conn.execute(f"PRAGMA user_version = {number}")
            conn.commit()


@contextmanager
def get_db(settings: Settings) -> Iterator[sqlite3.Connection]:
    conn = connect(settings.db_path)
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
