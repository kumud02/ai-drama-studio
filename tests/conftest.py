"""Test fixtures: every test gets its own temporary data directory."""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

# Importing app.main builds the module-level uvicorn app, which opens a database.
# Point that import at a throwaway folder so collecting tests never migrates the
# real data/ directory.
_IMPORT_DATA = tempfile.TemporaryDirectory(prefix="ai-drama-import-")
os.environ.setdefault("ADS_DATA_DIR", str(Path(_IMPORT_DATA.name) / "data"))

from app.config import Settings  # noqa: E402
from app.main import create_app  # noqa: E402


@pytest.fixture
def settings(tmp_path) -> Settings:
    return Settings(
        data_dir=tmp_path / "data",
        # Nothing listens on port 9, so provider checks fail fast and offline.
        ollama_base_url="http://127.0.0.1:9",
        ollama_timeout=1.0,
        health_timeout=0.3,
    )


@pytest.fixture
def app(settings: Settings):
    return create_app(settings)


@pytest.fixture
def client(app):
    # The loopback guard rejects unknown Host headers, so tests address the app
    # the way a browser does.
    with TestClient(app, base_url="http://127.0.0.1") as test_client:
        yield test_client
