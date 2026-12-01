"""Deleting a story resets it and everything generated from its scenes."""

from __future__ import annotations

import time


def _wait(client, job_id: str, timeout: float = 120.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        job = client.get(f"/api/jobs/{job_id}").json()
        if job["status"] in {"completed", "failed", "cancelled"}:
            return job
        time.sleep(0.1)
    raise AssertionError(f"job {job_id} did not finish")


def test_delete_story_clears_versions_media_and_locks(client):
    project = client.post(
        "/api/projects",
        json={"title": "Reset probe", "idea": "A story to delete.", "language": "en"},
    ).json()
    pid = project["id"]
    generated = client.post(
        f"/api/projects/{pid}/story/generate",
        json={"provider": "mock", "model": "mock", "scene_count": 3},
    )
    assert _wait(client, generated.json()["job_id"])["status"] == "completed"

    scene = client.get(f"/api/projects/{pid}/story").json()["document"]["scenes"][0]
    image = _wait(
        client,
        client.post(
            f"/api/projects/{pid}/scenes/{scene['id']}/image", json={"provider": "mock"}
        ).json()["job_id"],
    )
    client.post(f"/api/projects/{pid}/media/{image['result']['asset_id']}/approve")
    client.put(f"/api/projects/{pid}/locks", json={"kind": "script", "locked": True})
    assert client.get(f"/api/projects/{pid}/media").json()["assets"]

    deleted = client.delete(f"/api/projects/{pid}/story")
    assert deleted.status_code == 204, deleted.text

    assert client.get(f"/api/projects/{pid}/story").json().get("version") is None
    assert client.get(f"/api/projects/{pid}/media").json()["assets"] == []
    assert client.get(f"/api/projects/{pid}/locks").json()["locks"] == []
    assert client.get(f"/api/projects/{pid}").json()["stage"] == "DRAFT"
    flow = client.get(f"/api/projects/{pid}/flow").json()
    assert flow["current"] == "story"
    assert flow["steps"][0]["done"] is False
    # Deleting again is a no-op, not an error.
    assert client.delete(f"/api/projects/{pid}/story").status_code == 204
