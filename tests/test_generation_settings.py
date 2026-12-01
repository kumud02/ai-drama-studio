"""Generation defaults, per-scene overrides and autosaved story drafts."""

from __future__ import annotations

import time

from app.routers.audio import BatchVoiceChoice, BatchVoiceRequest, _voice_choice
from app.routers.media import (
    BatchImageChoice,
    BatchImageRequest,
    BatchVideoChoice,
    BatchVideoRequest,
    _image_choice,
    _video_choice,
)

PROJECT = {
    "title": "Settings Test",
    "idea": "A courier crosses a flooded city.",
    "language": "en",
    "aspect_ratio": "9:16",
    "target_duration_sec": 30,
    "style": "cinematic drama",
    "audience": "family",
}


def _project(client) -> dict:
    response = client.post("/api/projects", json=PROJECT)
    assert response.status_code == 201, response.text
    return response.json()


def _wait(client, job_id: str, timeout: float = 20.0) -> dict:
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


def test_generation_defaults_round_trip_and_clear(client):
    project = _project(client)
    url = f"/api/projects/{project['id']}/generation-settings"

    assert client.get(url).json()["defaults"] == {
        "image_provider": "",
        "image_model": "",
        "video_provider": "",
        "voice_provider": "",
    }

    response = client.put(
        url,
        json={
            "defaults": {
                "image_provider": "draw-things",
                "image_model": "sd15",
                "video_provider": "mock",
                "voice_provider": "mock",
            }
        },
    )
    assert response.status_code == 200, response.text
    assert response.json()["defaults"]["image_provider"] == "draw-things"
    assert response.json()["defaults"]["image_model"] == "sd15"

    response = client.put(url, json={"defaults": {"image_model": ""}})
    assert response.status_code == 200, response.text
    assert response.json()["defaults"]["image_model"] == ""
    assert response.json()["defaults"]["image_provider"] == "draw-things"


def test_scene_override_is_kept_apart_from_defaults(client):
    project = _project(client)
    document = _story(client, project)
    scene_id = document["scenes"][0]["id"]
    url = f"/api/projects/{project['id']}/generation-settings"

    client.put(
        url,
        json={
            "defaults": {"image_provider": "draw-things", "video_provider": "mock"},
            "scenes": {scene_id: {"image_provider": "comfyui"}},
        },
    )
    data = client.get(url).json()
    assert data["defaults"]["image_provider"] == "draw-things"
    assert data["scenes"][scene_id]["image_provider"] == "comfyui"

    # An empty override removes only that key, leaving the default intact.
    client.put(url, json={"scenes": {scene_id: {"image_provider": ""}}})
    data = client.get(url).json()
    # No keys remain for this scene, so it falls back to the project default.
    assert data["scenes"].get(scene_id, {}).get("image_provider", "") == ""
    assert data["defaults"]["image_provider"] == "draw-things"


def test_unknown_scene_override_is_rejected(client):
    project = _project(client)
    _story(client, project)
    response = client.put(
        f"/api/projects/{project['id']}/generation-settings",
        json={"scenes": {"scene-999": {"image_provider": "draw-things"}}},
    )
    assert response.status_code == 404
    assert "scene-999" in response.text


def test_per_scene_batch_choices_fall_back_to_the_request_default():
    image = BatchImageRequest(
        provider="mock",
        model="base",
        choices={"scene-001": BatchImageChoice(provider="draw-things", model="sd15")},
    )
    assert _image_choice(image, None, None, "scene-001", {"mock", "draw-things"}) == (
        "draw-things",
        "sd15",
        "explicit",
    )
    assert _image_choice(image, None, None, "scene-002", {"mock", "draw-things"}) == (
        "mock",
        "base",
        "explicit",
    )

    video = BatchVideoRequest(
        provider="mock",
        choices={"scene-001": BatchVideoChoice(provider="ltx")},
    )
    assert _video_choice(video, None, None, "scene-001", {"mock", "ltx"}) == (
        "ltx",
        "explicit",
    )
    assert _video_choice(video, None, None, "scene-002", {"mock", "ltx"}) == (
        "mock",
        "explicit",
    )

    voice = BatchVoiceRequest(
        provider="mock",
        choices={"scene-001": BatchVoiceChoice(provider="voicestudio")},
    )
    assert _voice_choice(voice, "scene-001", "mock") == "voicestudio"
    assert _voice_choice(voice, "scene-002", "mock") == "mock"


def test_batch_rejects_a_scene_engine_that_is_not_installed(client):
    project = _project(client)
    document = _story(client, project)
    scene_id = document["scenes"][0]["id"]
    response = client.post(
        f"/api/projects/{project['id']}/images",
        json={
            "provider": "mock",
            "choices": {scene_id: {"provider": "not-installed", "model": ""}},
        },
    )
    assert response.status_code == 409, response.text
    assert "not-installed" in response.text


def test_draft_does_not_create_a_version_and_is_cleared_by_save(client):
    project = _project(client)
    document = _story(client, project)
    story_url = f"/api/projects/{project['id']}/story"
    draft_url = f"{story_url}/draft"

    assert client.get(draft_url).json()["document"] is None
    document["title"] = "An unsaved draft title"
    response = client.put(draft_url, json={"document": document})
    assert response.status_code == 200, response.text
    assert response.json()["document"]["title"] == "An unsaved draft title"

    # The draft is editor state, not a new story version.
    saved = client.get(story_url).json()
    assert saved["version"]["version"] == 1
    assert saved["document"]["title"] != "An unsaved draft title"
    assert client.get(draft_url).json()["document"]["title"] == "An unsaved draft title"

    # Saving the draft as a real version supersedes and removes it.
    saved_document = client.get(story_url).json()["document"]
    saved_document["title"] = "Saved title"
    response = client.put(story_url, json={"document": saved_document})
    assert response.status_code == 200, response.text
    assert response.json()["version"]["version"] == 2
    assert client.get(draft_url).json()["document"] is None


def test_draft_can_be_discarded(client):
    project = _project(client)
    document = _story(client, project)
    draft_url = f"/api/projects/{project['id']}/story/draft"
    client.put(draft_url, json={"document": document})
    assert client.get(draft_url).json()["document"] is not None
    assert client.delete(draft_url).status_code == 204
    assert client.get(draft_url).json()["document"] is None
