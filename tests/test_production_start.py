"""Start production is always actionable: reuse a live job, settle a dead run."""

from __future__ import annotations

import time

from app.services import job_service, production_service


def _wait(client, job_id: str, timeout: float = 120.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        job = client.get(f"/api/jobs/{job_id}").json()
        if job["status"] in {"completed", "failed", "cancelled"}:
            return job
        time.sleep(0.1)
    raise AssertionError(f"job {job_id} did not finish")


def _project_with_story(client) -> dict:
    project = client.post(
        "/api/projects",
        json={"title": "Production probe", "idea": "A short test.", "language": "en"},
    ).json()
    started = client.post(
        f"/api/projects/{project['id']}/story/generate",
        json={"provider": "mock", "model": "mock", "scene_count": 1},
    )
    assert _wait(client, started.json()["job_id"])["status"] == "completed"
    return project


def test_a_run_whose_job_died_is_marked_failed(client, settings):
    project = _project_with_story(client)
    run = production_service.create_run(settings, project["id"], {})
    job_id = job_service.create_job(settings, project["id"], "production", "Full production")
    production_service.update_run(settings, run["id"], job_id=job_id, status="running")
    job_service.cancel_job(settings, job_id)

    data = client.get(f"/api/projects/{project['id']}/production").json()
    assert data["run"]["status"] == "failed"
    assert data["run"]["error"]


def test_start_while_a_production_is_live_reattaches_instead_of_refusing(client, settings):
    project = _project_with_story(client)
    live_id = job_service.create_job(settings, project["id"], "production", "Full production")
    run = production_service.create_run(settings, project["id"], {})
    production_service.update_run(settings, run["id"], job_id=live_id, status="running")

    response = client.post(
        f"/api/projects/{project['id']}/production", json={"image_provider": "mock"}
    )
    assert response.status_code == 202, response.text
    assert response.json()["job_id"] == live_id
    assert response.json()["run_id"] == run["id"]
