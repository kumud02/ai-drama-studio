import uuid

import pytest

from app.services.storage import (
    UnsafePathError,
    ensure_within,
    project_dir_name,
    project_path,
    slugify,
)


def test_slugify_basic():
    assert slugify("The Letter From My Village") == "the-letter-from-my-village"
    assert slugify("  Villain's  Return!! ") == "villain-s-return"


def test_slugify_neutralizes_path_characters():
    slug = slugify("../../etc/passwd")
    assert "/" not in slug and ".." not in slug


def test_slugify_devanagari_falls_back():
    assert slugify("गाउँको चिठ्ठी") == "project"


def test_project_dir_name_is_unique_and_short():
    first = project_dir_name("Same Title", str(uuid.uuid4()))
    second = project_dir_name("Same Title", str(uuid.uuid4()))
    assert first != second
    assert len(first) <= 50
    assert first.startswith("same-title-")


def test_ensure_within_rejects_escape(tmp_path):
    root = tmp_path / "projects"
    root.mkdir()
    assert ensure_within(root, root / "ok") == (root / "ok").resolve()
    with pytest.raises(UnsafePathError):
        ensure_within(root, root / ".." / "secrets")


def test_project_path_rejects_traversal(settings):
    with pytest.raises(UnsafePathError):
        project_path(settings, "../outside")
