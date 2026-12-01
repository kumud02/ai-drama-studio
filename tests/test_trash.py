"""Projects move to Trash on delete and can be restored."""

from __future__ import annotations

import time


def _project(client) -> dict:
    response = client.post(
        "/api/projects", json={"title": "Trash Probe", "idea": "A test of recovery."}
    )
    assert response.status_code == 201
    return response.json()


def _wait(client, job_id: str) -> dict:
    for _ in range(120):
        job = client.get(f"/api/jobs/{job_id}").json()
        if job["status"] in ("completed", "failed"):
            return job
        time.sleep(0.05)
    raise AssertionError("job did not finish")


def _story(client, project: dict) -> dict:
    response = client.post(
        f"/api/projects/{project['id']}/story/generate",
        json={"provider": "mock", "model": "mock", "scene_count": 2},
    )
    assert response.status_code == 202
    _wait(client, response.json()["job_id"])
    return client.get(f"/api/projects/{project['id']}/story").json()["document"]


def test_delete_moves_to_trash_and_restore_brings_it_back(client, settings):
    project = _project(client)
    document = _story(client, project)
    scene = document["scenes"][0]
    image = client.post(
        f"/api/projects/{project['id']}/scenes/{scene['id']}/image",
        json={"provider": "mock"},
    )
    assert image.status_code == 202
    _wait(client, image.json()["job_id"])
    asset = client.get(
        f"/api/projects/{project['id']}/media?asset_type=scene_image"
    ).json()["assets"][0]
    file_path = settings.data_dir / "projects" / project["dir_name"] / asset["file_path"].split("/media/")[-1]
    assert file_path.is_file()

    assert client.delete(f"/api/projects/{project['id']}").status_code == 204
    titles = [row["title"] for row in client.get("/api/projects").json()]
    assert "Trash Probe" not in titles
    trash = client.get("/api/projects/trash").json()
    assert [row["id"] for row in trash] == [project["id"]]

    restored = client.post(f"/api/projects/{project['id']}/restore")
    assert restored.status_code == 200
    assert client.get("/api/projects/trash").json() == []
    titles = [row["title"] for row in client.get("/api/projects").json()]
    assert "Trash Probe" in titles
    assert client.get(f"/api/projects/{project['id']}/story").json()["document"]["title"]
    assert client.get(f"/api/projects/{project['id']}/media").json()["assets"]


def test_permanent_delete_removes_trash_and_rows(client, settings):
    project = _project(client)
    assert client.delete(f"/api/projects/{project['id']}").status_code == 204
    assert client.delete(f"/api/projects/{project['id']}/permanent").status_code == 204
    assert client.get("/api/projects/trash").json() == []
    assert not (settings.data_dir / "trash" / project["dir_name"]).exists()
    assert client.get(f"/api/projects/{project['id']}").status_code == 404


def test_ai_calls_cover_image_and_narration_jobs(client):
    project = _project(client)
    document = _story(client, project)
    scene = document["scenes"][0]
    for endpoint in ("image", "voice"):
        response = client.post(
            f"/api/projects/{project['id']}/scenes/{scene['id']}/{endpoint}",
            json={"provider": "mock"},
        )
        assert response.status_code == 202
        _wait(client, response.json()["job_id"])
    calls = client.get(f"/api/projects/{project['id']}/story/ai-calls").json()["calls"]
    kinds = {call["kind"] for call in calls}
    assert {"scene_image", "scene_voice"} <= kinds
    image_call = next(call for call in calls if call["kind"] == "scene_image")
    assert image_call["provider"] == "mock"
    assert image_call["request"]
    assert "scenes/" in image_call["response"]


def test_character_prompt_is_a_stored_asset(client, settings):
    project = _project(client)
    document = _story(client, project)
    character = document["characters"][0]

    created = client.post(
        f"/api/projects/{project['id']}/characters/{character['id']}/prompt"
    )
    assert created.status_code == 200
    asset = created.json()
    assert asset["asset_type"] == "character_prompt"
    assert asset["character_id"] == character["id"]
    assert character["name"] in asset["prompt"]
    path = settings.projects_dir / project["dir_name"] / asset["file_path"]
    assert path.is_file()
    assert path.read_text(encoding="utf-8") == asset["prompt"]

    second = client.post(
        f"/api/projects/{project['id']}/characters/{character['id']}/prompt"
    )
    assert second.status_code == 200
    assert second.json()["id"] != asset["id"]

    client.put(
        f"/api/projects/{project['id']}/locks",
        json={"kind": "character", "target_id": character["id"], "locked": True},
    )
    blocked = client.post(
        f"/api/projects/{project['id']}/characters/{character['id']}/prompt"
    )
    assert blocked.status_code == 423
    client.put(
        f"/api/projects/{project['id']}/locks",
        json={"kind": "character", "target_id": character["id"], "locked": False},
    )

    assert client.delete(f"/api/projects/{project['id']}/media/{asset['id']}").status_code == 204
    assert not path.exists()
    remaining = client.get(
        f"/api/projects/{project['id']}/media?asset_type=character_prompt"
    ).json()["assets"]
    assert [row["id"] for row in remaining] == [second.json()["id"]]


def test_single_scene_story_is_allowed(client):
    project = _project(client)
    response = client.post(
        f"/api/projects/{project['id']}/story/generate",
        json={"provider": "mock", "model": "mock", "scene_count": 1},
    )
    assert response.status_code == 202
    _wait(client, response.json()["job_id"])
    document = client.get(f"/api/projects/{project['id']}/story").json()["document"]
    assert len(document["scenes"]) == 1
