"""Phase 4: optional review cut, untested-line review, and run delta."""

from __future__ import annotations

import time

from app.database import utcnow
from app.services import media_service, production_service, project_store

PROJECT = {
    "title": "Phase Four",
    "idea": "Two friends repair a radio before the last bus.",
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


def test_preview_is_an_optional_review_cut(client):
    project = _project(client)
    flow = client.get(f"/api/projects/{project['id']}/flow").json()
    preview = next(step for step in flow["steps"] if step["id"] == "preview")
    assert preview["title"] == "Review cut"
    assert preview["optional"] is True
    assert preview["done"] is False
    assert flow["current"] != "preview"
    assert flow["next_action"]["step"] != "preview"


def test_run_summary_counts_only_real_deltas():
    run = {
        "status": "completed",
        "stage": "export",
        "created_at": "2026-11-30T10:00:00+00:00",
        "finished_at": "2026-11-30T10:00:12+00:00",
        "log": [
            {"stage": "references", "action": "rendering"},
            {"stage": "references", "action": "generated"},
            {"stage": "images", "action": "reused"},
            {"stage": "images", "action": "generated"},
            {"stage": "clips", "action": "skipped"},
            {"stage": "clips", "action": "failed"},
            {"stage": "export", "action": "exported"},
        ],
    }
    summary = production_service.summarize_run(
        run,
        export={"url": "/api/projects/p/media/film.mp4", "verified": True},
    )
    assert summary["generated"] == 2
    assert summary["reused"] == 1
    assert summary["skipped"] == 1
    assert summary["failed"] == 1
    assert summary["duration_sec"] == 12
    assert summary["has_export"] is True
    assert [stage["stage"] for stage in summary["stages"]] == [
        "references",
        "images",
        "clips",
    ]


def test_untested_lines_are_listed_with_scene_context(client):
    project = _project(client)
    _story(client, project)
    flow = client.get(f"/api/projects/{project['id']}/flow").json()
    dialogue = next(
        check for check in flow["preflight"]["checks"] if check["id"] == "dialogue"
    )
    items = dialogue["items"]
    assert dialogue["remaining"] == len(items)
    assert items
    assert all(item["scene_id"] and item["text"] for item in items)
    assert all(item["reason"] == "No take yet" for item in items)
    assert [item["scene_order"] for item in items] == sorted(
        item["scene_order"] for item in items
    )


def test_production_status_includes_a_finished_film_link(client, settings):
    project = _project(client)
    _story(client, project)
    stored = project_store.fetch_project(settings, project["id"])
    export = media_service.register(
        settings,
        stored,
        asset_type="export",
        file_path="exports/film.mp4",
        provider="ffmpeg",
        status="approved",
        duration_sec=12.0,
        options={"verification": {"ok": True}},
    )
    run = production_service.create_run(settings, stored.id, {})
    production_service.append_log(
        settings,
        run["id"],
        {"stage": "images", "action": "generated", "message": "scene image", "ok": True},
    )
    production_service.update_run(
        settings,
        run["id"],
        status="completed",
        stage="export",
        finished_at=utcnow(),
    )

    data = client.get(f"/api/projects/{project['id']}/production").json()
    summary = data["summary"]
    assert summary["generated"] == 1
    assert summary["has_export"] is True
    assert summary["export"]["asset_id"] == export["id"]
    assert summary["export"]["url"] == export["url"]
    assert summary["export"]["verified"] is True
