"""One-scene preview: cues, timeline data, options and the rendered MP4."""

from __future__ import annotations

import time

import pytest

from app.services import ffmpeg_service, subtitle_service


def _wait(client, job_id: str, timeout: float = 240.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        job = client.get(f"/api/jobs/{job_id}").json()
        if job["status"] in {"completed", "failed", "cancelled"}:
            return job
        time.sleep(0.1)
    raise AssertionError(f"job {job_id} did not finish")


def _project(client) -> dict:
    return client.post(
        "/api/projects",
        json={
            "title": "Preview Probe",
            "idea": "A short scene to review.",
            "language": "en",
            "target_duration_sec": 10,
        },
    ).json()


def _story(client, project: dict, scenes: int = 1) -> dict:
    response = client.post(
        f"/api/projects/{project['id']}/story/generate",
        json={"provider": "mock", "model": "mock", "scene_count": scenes},
    )
    assert _wait(client, response.json()["job_id"])["status"] == "completed"
    return client.get(f"/api/projects/{project['id']}/story").json()["document"]


def _clip(client, project: dict, scene: dict) -> dict:
    pid = project["id"]
    image = _wait(
        client,
        client.post(
            f"/api/projects/{pid}/scenes/{scene['id']}/image",
            json={"provider": "mock"},
        ).json()["job_id"],
    )
    client.post(f"/api/projects/{pid}/media/{image['result']['asset_id']}/approve")
    clip = _wait(
        client,
        client.post(
            f"/api/projects/{pid}/scenes/{scene['id']}/video",
            json={"provider": "mock"},
        ).json()["job_id"],
    )
    client.post(f"/api/projects/{pid}/media/{clip['result']['asset_id']}/approve")
    return clip["result"]


@pytest.mark.slow
def test_preview_lists_the_timeline_cues_and_reuses_the_same_render(client, settings):
    project = _project(client)
    document = _story(client, project)
    scene = document["scenes"][0]
    _clip(client, project, scene)

    state = client.get(f"/api/projects/{project['id']}/scenes/{scene['id']}/preview")
    assert state.status_code == 200
    data = state.json()
    assert data["scene"]["duration"] > 0
    assert data["source"]["asset_id"]
    assert data["source"]["lip_synced"] is False
    assert data["preview"] is None
    assert data["cues"], "the preview must carry subtitle cues"
    assert len(data["lines"]) == len(scene["dialogue"])
    assert all(line["character"] for line in data["lines"])
    assert data["voices"] == ["dialogue", "narration", "none"]

    started = client.post(
        f"/api/projects/{project['id']}/scenes/{scene['id']}/preview",
        json={"voice": "dialogue", "sfx": True, "music": False},
    )
    assert started.status_code == 202, started.text
    job = _wait(client, started.json()["job_id"])
    assert job["status"] == "completed", job

    data = client.get(f"/api/projects/{project['id']}/scenes/{scene['id']}/preview").json()
    preview = data["preview"]
    assert preview["url"].endswith(".mp4")
    assert preview["stale"] is False
    assert preview["options"] == {"voice": "dialogue", "sfx": True, "music": False}
    path = settings.projects_dir / project["dir_name"] / data["preview"]["url"].split(
        f"/media/{project['id']}/"
    )[-1]
    assert path.is_file()
    assert ffmpeg_service.probe(path)["has_audio"] is True

    again = client.post(
        f"/api/projects/{project['id']}/scenes/{scene['id']}/preview",
        json={"voice": "dialogue", "sfx": True, "music": False},
    )
    assert again.status_code == 200, again.text
    assert again.json()["reused"] is True
    assert again.json()["asset_id"] == preview["asset_id"]

    silent = client.post(
        f"/api/projects/{project['id']}/scenes/{scene['id']}/preview",
        json={"voice": "none", "sfx": False, "music": False},
    )
    assert silent.status_code == 202
    assert _wait(client, silent.json()["job_id"])["status"] == "completed"
    updated = client.get(
        f"/api/projects/{project['id']}/scenes/{scene['id']}/preview"
    ).json()["preview"]
    assert updated["options"]["voice"] == "none"
    assert updated["asset_id"] != preview["asset_id"]


def test_preview_needs_an_approved_clip(client):
    project = _project(client)
    document = _story(client, project)
    scene = document["scenes"][0]
    response = client.post(
        f"/api/projects/{project['id']}/scenes/{scene['id']}/preview", json={}
    )
    assert response.status_code == 409
    assert "clip" in response.json()["detail"].lower()


def test_srt_parsing_round_trips_cues():
    cues = subtitle_service.parse_srt(
        "1\n00:00:01,000 --> 00:00:03,500\nRiya: Hello\nthere\n\n"
        "2\n00:00:04,000 --> 00:00:06,000\nSecond line\n"
    )
    assert cues == [
        {"start": 1.0, "end": 3.5, "text": "Riya: Hello there"},
        {"start": 4.0, "end": 6.0, "text": "Second line"},
    ]
