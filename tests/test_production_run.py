"""Full production run: orchestration, reuse, pause/resume and failure recovery.

Mock providers only: nothing leaves the machine and no real project is touched.
"""

from __future__ import annotations

import time

import pytest

from app.services import image_service, media_service, project_store, scene_media_service

# A full production run renders every scene and the film: too slow for the fast loop.
pytestmark = pytest.mark.slow

PROJECT = {
    "title": "Production Run Test",
    "idea": "A potter teaches a girl to rebuild a lamp.",
    "language": "en",
    "aspect_ratio": "9:16",
    "target_duration_sec": 10,
    "style": "cinematic animated drama",
    "audience": "",
}


def _wait(client, job_id: str, timeout: float = 240.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        job = client.get(f"/api/jobs/{job_id}").json()
        if job["status"] in {"completed", "failed", "cancelled"}:
            return job
        time.sleep(0.1)
    raise AssertionError(f"job {job_id} did not finish")


def _setup(client) -> dict:
    project = client.post("/api/projects", json=PROJECT).json()
    job = _wait(
        client,
        client.post(
            f"/api/projects/{project['id']}/story/generate",
            json={"provider": "mock", "model": "mock", "scene_count": 2},
        ).json()["job_id"],
    )
    assert job["status"] == "completed"
    return project


def _start(client, project, **options) -> dict:
    body = {"image_provider": "mock", "video_provider": "mock", **options}
    response = client.post(f"/api/projects/{project['id']}/production", json=body)
    assert response.status_code == 202, response.text
    return response.json()


def _run(client, project) -> dict:
    job = _wait(client, _start(client, project)["job_id"])
    assert job["status"] == "completed", job
    return client.get(f"/api/projects/{project['id']}/production").json()["run"]


def _assets(settings, project, asset_type: str, scene_id: str = "") -> list[dict]:
    return media_service.list_assets(
        settings, project.id, asset_type=asset_type, scene_id=scene_id or None
    )


def test_full_run_completes_and_second_run_reuses_everything(client, settings):
    project = _setup(client)

    run = _run(client, project)
    assert run["status"] == "completed"
    assert run["stage"] == "export"
    stages = {entry["stage"] for entry in run["log"]}
    assert {
        "references",
        "images",
        "clips",
        "voice",
        "subtitles",
        "music",
        "validate",
        "export",
    } <= stages
    assert any(entry["action"] == "exported" for entry in run["log"])

    exports = client.get(f"/api/projects/{project['id']}/exports").json()["exports"]
    assert len(exports) == 1
    assert exports[0]["settings"]["verification"]["ok"] is True

    from app.services import project_store

    stored = project_store.fetch_project(settings, project["id"])
    before = {
        asset_type: len(_assets(settings, stored, asset_type))
        for asset_type in ("scene_image", "scene_clip", "narration", "subtitle", "music", "export")
    }

    second = _run(client, project)
    assert second["status"] == "completed"
    after = {
        asset_type: len(_assets(settings, stored, asset_type))
        for asset_type in before
    }
    assert after["scene_image"] == before["scene_image"]
    assert after["scene_clip"] == before["scene_clip"]
    assert after["narration"] == before["narration"]
    assert after["music"] == before["music"]
    # A second export is a new file (rendering is intentional), nothing else.
    assert after["export"] == before["export"] + 1


def test_run_pauses_for_review_and_resumes(client, settings):
    project = _setup(client)

    started = _start(client, project, auto_approve=False, stages=["references"])
    job = _wait(client, started["job_id"])
    assert job["status"] == "completed", job
    run = client.get(f"/api/projects/{project['id']}/production").json()["run"]
    assert run["status"] == "paused"
    assert run["stage"] == "references"

    resumed = _start(
        client, project, resume=True, auto_approve=True, stages=["images", "clips"]
    )
    assert resumed["job_id"] != started["job_id"]
    job = _wait(client, resumed["job_id"])
    assert job["status"] == "completed", job
    final = client.get(f"/api/projects/{project['id']}/production").json()["run"]
    assert final["status"] == "completed"
    assert final["stage"] == "clips"
    assert final["id"] == run["id"]

    from app.services import project_store

    stored = project_store.fetch_project(settings, project["id"])
    images = [a for a in _assets(settings, stored, "scene_image") if a["status"] == "approved"]
    clips = [a for a in _assets(settings, stored, "scene_clip") if a["status"] == "approved"]
    assert len(images) == 2 and len(clips) == 2


def test_failed_stage_keeps_finished_scenes_and_resume_retries_only_the_gap(
    client, settings, monkeypatch
):
    project = _setup(client)
    state = {"failed": False}
    original = scene_media_service.generate_scene_image

    def flaky(settings_, project_, document_, scene, provider, model="", prompt=""):
        if scene.id == "scene-002" and not state["failed"]:
            state["failed"] = True
            raise image_service.ProviderUnavailable("engine crashed once")
        return original(settings_, project_, document_, scene, provider, model, prompt)

    monkeypatch.setattr(scene_media_service, "generate_scene_image", flaky)

    started = _start(client, project, stages=["images"])
    job = _wait(client, started["job_id"])
    assert job["status"] == "failed"
    run = client.get(f"/api/projects/{project['id']}/production").json()["run"]
    assert run["status"] == "failed"
    assert run["stage"] == "images"
    assert "scene-002" in run["error"]

    from app.services import project_store

    stored = project_store.fetch_project(settings, project["id"])
    first = [
        asset
        for asset in _assets(settings, stored, "scene_image", "scene-001")
        if asset["status"] == "approved"
    ]
    assert len(first) == 1
    assert not [
        asset
        for asset in _assets(settings, stored, "scene_image", "scene-002")
        if asset["status"] == "approved"
    ]

    resumed = _start(client, project, resume=True, stages=["images"])
    job = _wait(client, resumed["job_id"])
    assert job["status"] == "completed", job
    final = client.get(f"/api/projects/{project['id']}/production").json()["run"]
    assert final["status"] == "completed"
    assert final["id"] == run["id"]
    second = [
        asset
        for asset in _assets(settings, stored, "scene_image", "scene-002")
        if asset["status"] == "approved"
    ]
    assert len(second) == 1
    # The scene that finished before the failure was reused, not redrawn.
    still_one = [
        asset
        for asset in _assets(settings, stored, "scene_image", "scene-001")
        if asset["status"] == "approved"
    ]
    assert len(still_one) == 1


def test_second_start_reattaches_to_the_active_run(client, monkeypatch):
    """A Start while a run is live resumes/attaches to it instead of starting a second."""
    project = _setup(client)
    blocker = {"release": False}
    original = scene_media_service.generate_scene_image

    def slow(*args, **kwargs):
        while not blocker["release"]:
            time.sleep(0.05)
        return original(*args, **kwargs)

    monkeypatch.setattr(scene_media_service, "generate_scene_image", slow)
    started = _start(client, project, stages=["images"])
    try:
        again = client.post(
            f"/api/projects/{project['id']}/production",
            json={"image_provider": "mock", "stages": ["images"]},
        )
        # The endpoint deliberately re-attaches so the button always does something.
        assert again.status_code == 202, again.text
        body = again.json()
        assert body["resumed"] is True
        assert body["job_id"] == started["job_id"]
        assert body["run_id"] == started["run_id"]
    finally:
        blocker["release"] = True
        _wait(client, started["job_id"])


def test_full_run_uses_scene_direction_in_image_and_clip_prompts(client, settings):
    project = _setup(client)
    document = client.get(f"/api/projects/{project['id']}/story").json()["document"]
    scene = document["scenes"][0]
    scene["shot"] = "wide establishing"
    scene["camera"] = "locked-off tripod"
    scene["lighting"] = "overcast noon light"
    scene["continuity"] = "the lamp is wrapped in red cloth"
    saved = client.put(f"/api/projects/{project['id']}/story", json={"document": document})
    assert saved.status_code == 200, saved.text

    run = _run(client, project)
    assert run["status"] == "completed"

    stored = project_store.fetch_project(settings, project["id"])
    images = _assets(settings, stored, "scene_image", scene["id"])
    assert images
    assert "camera: locked-off tripod" in images[0]["prompt"]
    assert "Continuity: the lamp is wrapped in red cloth." in images[0]["prompt"]
    clips = _assets(settings, stored, "scene_clip", scene["id"])
    assert clips
    assert "locked-off tripod" in clips[0]["prompt"]
