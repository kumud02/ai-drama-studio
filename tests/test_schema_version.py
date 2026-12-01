"""Schema versioning: one ordered migration list, recorded in PRAGMA user_version."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from app.database import LATEST_SCHEMA_VERSION, MIGRATIONS, init_db


def _version(path: Path) -> int:
    with sqlite3.connect(path) as conn:
        return conn.execute("PRAGMA user_version").fetchone()[0]


def _columns(path: Path, table: str) -> set[str]:
    with sqlite3.connect(path) as conn:
        return {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}


def _make_untracked(settings) -> None:
    """Turn the current database into one created before version tracking."""
    with sqlite3.connect(settings.db_path) as conn:
        conn.execute("PRAGMA user_version = 0")
        conn.executescript(
            """
            ALTER TABLE projects DROP COLUMN deleted_at;
            ALTER TABLE generation_jobs DROP COLUMN progress_done;
            ALTER TABLE generation_jobs DROP COLUMN progress_total;
            ALTER TABLE generation_jobs DROP COLUMN progress_note;
            ALTER TABLE generation_jobs DROP COLUMN started_at;
            ALTER TABLE generation_jobs DROP COLUMN finished_at;
            ALTER TABLE generation_jobs DROP COLUMN duration_ms;
            INSERT INTO meta (key, value) VALUES ('schema_version', '8');
            INSERT INTO projects (id, title, dir_name, created_at, updated_at)
                VALUES ('p1', 'Kept', 'kept', 'now', 'now');
            INSERT INTO asset_locks (project_id, kind, target_id, created_at)
                VALUES ('p1', 'scene', '', 'now');
            """
        )


def test_migrations_are_numbered_in_order():
    numbers = [number for number, _, _ in MIGRATIONS]
    assert numbers == list(range(1, LATEST_SCHEMA_VERSION + 1))
    assert MIGRATIONS[-1][0] == LATEST_SCHEMA_VERSION


def test_fresh_and_untracked_databases_end_at_the_same_version(settings):
    init_db(settings)
    assert _version(settings.db_path) == LATEST_SCHEMA_VERSION
    init_db(settings)
    assert _version(settings.db_path) == LATEST_SCHEMA_VERSION

    _make_untracked(settings)
    init_db(settings)

    assert _version(settings.db_path) == LATEST_SCHEMA_VERSION
    assert "deleted_at" in _columns(settings.db_path, "projects")
    assert "progress_done" in _columns(settings.db_path, "generation_jobs")
    with sqlite3.connect(settings.db_path) as conn:
        assert conn.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone() is None
        assert conn.execute("SELECT COUNT(*) FROM asset_locks").fetchone()[0] == 0
        row = conn.execute("SELECT title FROM projects WHERE id = 'p1'").fetchone()
        assert row is not None and row[0] == "Kept"


def test_a_newer_database_is_refused_instead_of_half_opened(settings):
    init_db(settings)
    with sqlite3.connect(settings.db_path) as conn:
        conn.execute(f"PRAGMA user_version = {LATEST_SCHEMA_VERSION + 1}")

    with pytest.raises(RuntimeError, match="newer than this app"):
        init_db(settings)
