"""Batch generation and review-adjacent locking added in Phase 3."""

from __future__ import annotations

import time

import pytest

from app.models.story import DialogueLine
from app.routers import audio as audio_router
from app.routers.audio import _line_is_current
from app.services import lock_service, media_service, project_store, tts_service

PROJECT = {
    "title": "Phase Three",
    "idea": "A brother and sister repair an old radio before dawn.",
    "language": "en",
    "aspect_ratio": "9:16",
    "target_duration_sec": 20,
    "style": "cinematic animated drama",
    "audience": "family",
}


def _project(client) -> dict:
    response = client.post("/api/projects", json=PROJECT)
    assert response.status_code == 201, response.text
    return response.json()


def _wait(client, job_id: str, timeout: float = 90.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        job = client.get(f"/api/jobs/{job_id}").json()
        if job["status"] in {"completed", "failed", "cancelled"}:
            return job
        time.sleep(0.05)
    raise AssertionError("job did not finish in time")


def _story(client, project) -> dict:
    response = client.post(
        f"/api/projects/{project['id']}/story/generate",
        json={"provider": "mock", "model": "mock", "scene_count": 2},
    )
    assert response.status_code == 202, response.text
    assert _wait(client, response.json()["job_id"])["status"] == "completed"
    return client.get(f"/api/projects/{project['id']}/story").json()["document"]


def test_batch_references_skip_characters_that_already_have_one(client):
    project = _project(client)
    document = _story(client, project)
    assert document["characters"]
    url = f"/api/projects/{project['id']}/characters/images"
    response = client.post(url, json={"provider": "mock"})
    assert response.status_code == 202, response.text
    job = _wait(client, response.json()["job_id"])
    assert job["status"] == "completed", job
    assert job["result"]["count"] == len(document["characters"])
    assert job["result"]["failed"] == []

    assets = client.get(f"/api/projects/{project['id']}/media").json()["assets"]
    references = [asset for asset in assets if asset["asset_type"] == "character_reference"]
    assert len(references) == len(document["characters"])
    assert all(asset["status"] == "approved" for asset in references)

    again = client.post(url, json={"provider": "mock"})
    assert again.status_code == 409


def test_line_freshness_notices_changed_text_and_stale_takes():
    line = DialogueLine(text="We can still fix it.")
    current = {
        "status": "ready",
        "settings": {"source_text": "We can still fix it.", "accepted_text": ""},
    }
    assert _line_is_current(current, line, "")
    assert not _line_is_current({**current, "status": "stale"}, line, "")
    assert not _line_is_current(
        {**current, "settings": {"source_text": "Old words", "accepted_text": ""}},
        line,
        "",
    )
    assert not _line_is_current(
        {**current, "settings": {"source_text": line.text, "accepted_text": "Something else"}},
        line,
        "",
    )
    # A take from before accepted text was stored is only safe when it did not
    # use a naturalized version.
    legacy = {"status": "ready", "settings": {"source_text": line.text, "naturalized": False}}
    assert _line_is_current(legacy, line, "")
    naturalized = {"status": "ready", "settings": {"source_text": line.text, "naturalized": True}}
    assert not _line_is_current(naturalized, line, "")


def _approved_image(client, project, scene_id) -> dict:
    started = client.post(
        f"/api/projects/{project['id']}/scenes/{scene_id}/image",
        json={"provider": "mock"},
    )
    assert started.status_code == 202, started.text
    job = _wait(client, started.json()["job_id"])
    assert job["status"] == "completed", job
    asset_id = job["result"]["asset_id"]
    assert client.post(f"/api/projects/{project['id']}/media/{asset_id}/approve").status_code == 200
    assets = client.get(
        f"/api/projects/{project['id']}/media?scene_id={scene_id}&asset_type=scene_image"
    ).json()["assets"]
    return next(asset for asset in assets if asset["id"] == asset_id)


@pytest.mark.slow
def test_clip_batch_replaces_a_clip_after_its_source_image_changed(client):
    project = _project(client)
    document = _story(client, project)
    scene_id = document["scenes"][0]["id"]
    _approved_image(client, project, scene_id)

    started = client.post(
        f"/api/projects/{project['id']}/scenes/{scene_id}/video",
        json={"provider": "mock"},
    )
    assert started.status_code == 202, started.text
    job = _wait(client, started.json()["job_id"])
    assert job["status"] == "completed", job
    old_clip_id = job["result"]["asset_id"]
    assert client.post(
        f"/api/projects/{project['id']}/media/{old_clip_id}/approve"
    ).status_code == 200

    current = client.post(
        f"/api/projects/{project['id']}/videos",
        json={"provider": "mock", "only_missing": True},
    )
    assert current.status_code == 409, current.text

    _approved_image(client, project, scene_id)
    stale = client.post(
        f"/api/projects/{project['id']}/videos",
        json={"provider": "mock", "only_missing": True},
    )
    assert stale.status_code == 202, stale.text
    job = _wait(client, stale.json()["job_id"])
    assert job["status"] == "completed", job
    assets = client.get(
        f"/api/projects/{project['id']}/media?scene_id={scene_id}&asset_type=scene_clip"
    ).json()["assets"]
    old = next(asset for asset in assets if asset["id"] == old_clip_id)
    assert old["status"] == "stale"


def test_bulk_locks_cover_only_approved_assets_and_unlock_them(client, settings):
    project = _project(client)
    stored = project_store.fetch_project(settings, project["id"])
    reference = media_service.register(
        settings,
        stored,
        asset_type="character_reference",
        file_path="reference.png",
        provider="test",
        character_id="character-1",
        status="approved",
    )
    image = media_service.register(
        settings,
        stored,
        asset_type="scene_image",
        file_path="scene.png",
        provider="test",
        scene_id="scene-1",
        status="approved",
    )
    media_service.register(
        settings,
        stored,
        asset_type="scene_clip",
        file_path="scene.mp4",
        provider="test",
        scene_id="scene-1",
        status="ready",
    )
    url = f"/api/projects/{project['id']}/locks/bulk"

    response = client.put(url, json={"step": "characters", "locked": True})
    assert response.status_code == 200, response.text
    assert response.json()["count"] == 1
    locks = lock_service.list_locks(settings, stored.id)
    assert {(lock["kind"], lock["target_id"]) for lock in locks} == {
        ("character", reference["character_id"])
    }

    response = client.put(url, json={"step": "images", "locked": True})
    assert response.json()["count"] == 1  # the unapproved clip is not locked
    assert {
        (lock["kind"], lock["target_id"])
        for lock in lock_service.list_locks(settings, stored.id)
    } == {
        ("character", "character-1"),
        ("image", image["scene_id"]),
    }

    response = client.put(url, json={"step": "all", "locked": False})
    assert response.json()["count"] == 2
    assert lock_service.list_locks(settings, stored.id) == []
    assert client.put(url, json={"step": "wallpaper", "locked": True}).status_code == 422


def test_line_batch_refuses_when_voicestudio_is_unavailable(client, monkeypatch):
    project = _project(client)
    _story(client, project)
    monkeypatch.setattr(tts_service, "voicestudio_status", lambda settings: {"available": False})
    response = client.post(
        f"/api/projects/{project['id']}/dialogue-lines/voice",
        json={"only_missing": True},
    )
    assert response.status_code == 409


def test_line_batch_targets_each_missing_line_not_the_whole_scene(client, monkeypatch):
    project = _project(client)
    document = _story(client, project)
    expected = {
        scene["id"]: [index for index, line in enumerate(scene.get("dialogue") or []) if line["text"].strip()]
        for scene in document["scenes"]
    }
    expected = {scene_id: indexes for scene_id, indexes in expected.items() if indexes}
    assert expected

    calls: list[tuple[str, list[int]]] = []

    def fake_run_lines(settings, stored, scene_id, payload):
        calls.append((scene_id, list(payload.indexes)))
        return {"lines": [{"index": index} for index in payload.indexes], "errors": []}

    monkeypatch.setattr(tts_service, "voicestudio_status", lambda settings: {"available": True})
    monkeypatch.setattr(audio_router, "_run_lines", fake_run_lines)
    response = client.post(
        f"/api/projects/{project['id']}/dialogue-lines/voice",
        json={"only_missing": True},
    )
    assert response.status_code == 202, response.text
    assert response.json()["line_count"] == sum(len(indexes) for indexes in expected.values())
    assert _wait(client, response.json()["job_id"])["status"] == "completed"
    assert dict(calls) == expected
