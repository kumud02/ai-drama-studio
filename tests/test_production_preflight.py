"""The Start gate's pre-flight: story/script blockers and tested dialogue takes.

The Studio fetches this response fresh on every Start; these tests pin the rules
the gate relies on, including the accepted spoken text a take was made from.
"""

from __future__ import annotations

import time
import uuid

from app.database import get_db, utcnow
from app.services import media_service, project_store

PROJECT = {
    "title": "Pre-flight Test",
    "idea": "A short test.",
    "language": "en",
    "aspect_ratio": "9:16",
    "target_duration_sec": 10,
    "style": "cinematic",
    "audience": "family",
}


def _wait(client, job_id: str, timeout: float = 20.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        job = client.get(f"/api/jobs/{job_id}").json()
        if job["status"] in {"completed", "failed", "cancelled"}:
            return job
        time.sleep(0.05)
    raise AssertionError("job did not finish in time")


def _project(client) -> dict:
    response = client.post("/api/projects", json=PROJECT)
    assert response.status_code == 201, response.text
    return response.json()


def _story(client, project_id: str) -> dict:
    started = client.post(
        f"/api/projects/{project_id}/story/generate",
        json={"provider": "mock", "model": "mock", "scene_count": 1},
    )
    assert started.status_code == 202, started.text
    assert _wait(client, started.json()["job_id"])["status"] == "completed"
    document = client.get(f"/api/projects/{project_id}/story").json()["document"]
    assert document is not None
    return document


def _checks(client, project_id: str) -> tuple[dict, dict]:
    preflight = client.get(f"/api/projects/{project_id}/production").json()["preflight"]
    return preflight, {check["id"]: check for check in preflight["checks"]}


def _lock(client, project_id: str, kind: str, target_id: str, locked: bool) -> None:
    response = client.put(
        f"/api/projects/{project_id}/locks",
        json={"kind": kind, "target_id": target_id, "locked": locked},
    )
    assert response.status_code == 200, response.text


def _project_with_line(client, settings) -> tuple:
    project = _project(client)
    document = _story(client, project["id"])
    scene = document["scenes"][0]
    line_text = "Hello from the pre-flight test."
    scene["characters"] = []
    scene["dialogue"] = [{"character_id": "", "text": line_text, "emotion": ""}]
    saved = client.put(
        f"/api/projects/{project['id']}/story", json={"document": document}
    )
    assert saved.status_code == 200, saved.text
    return project_store.fetch_project(settings, project["id"]), scene["id"], line_text


def _accepted_draft(
    settings, project_id: str, scene_id: str, original: str, spoken: str
) -> None:
    now = utcnow()
    with get_db(settings) as conn:
        conn.execute(
            "INSERT OR REPLACE INTO dialogue_drafts "
            "(project_id, scene_id, line_index, original_text, naturalized_text, "
            " status, created_at, updated_at) "
            "VALUES (?, ?, 0, ?, ?, 'accepted', ?, ?)",
            (project_id, scene_id, original, spoken, now, now),
        )


def _take(settings, project, scene_id: str, line_text: str, **options) -> dict:
    return media_service.register(
        settings,
        project,
        asset_type="voice_line",
        file_path=f"assets/{uuid.uuid4().hex}.wav",
        provider="mock",
        scene_id=scene_id,
        status="approved",
        options={"line_index": 0, "source_text": line_text, **options},
    )


def test_preflight_gate_requires_a_story_and_a_locked_script(client):
    project = _project(client)
    project_id = project["id"]

    preflight, checks = _checks(client, project_id)
    assert checks["story"]["ok"] is False
    assert checks["script"]["ok"] is False
    assert preflight["ready"] is False

    _story(client, project_id)
    preflight, checks = _checks(client, project_id)
    assert checks["story"]["ok"] is True
    assert checks["script"]["ok"] is False
    assert preflight["ready"] is False

    _lock(client, project_id, "script", "", True)
    _, checks = _checks(client, project_id)
    assert checks["script"]["ok"] is True

    # Start re-reads this on every click; an unlock must show up immediately.
    _lock(client, project_id, "script", "", False)
    _, checks = _checks(client, project_id)
    assert checks["script"]["ok"] is False
    assert checks["script"]["detail"].startswith("Not locked")


def test_a_take_for_old_accepted_text_is_untested(client, settings):
    project, scene_id, line_text = _project_with_line(client, settings)
    _accepted_draft(
        settings, project.id, scene_id, line_text, "The newly accepted spoken line."
    )

    _take(
        settings,
        project,
        scene_id,
        line_text,
        naturalized=True,
        accepted_text="An older spoken line.",
    )
    _, checks = _checks(client, project.id)
    assert checks["dialogue"]["ok"] is False
    assert checks["dialogue"]["detail"] == "0/1 tested · 1 still to test"

    _take(
        settings,
        project,
        scene_id,
        line_text,
        naturalized=True,
        accepted_text="The newly accepted spoken line.",
    )
    _, checks = _checks(client, project.id)
    assert checks["dialogue"]["ok"] is True
    assert checks["dialogue"]["detail"] == "1/1 tested"


def test_a_legacy_accepted_take_without_recorded_text_is_untested(client, settings):
    project, scene_id, line_text = _project_with_line(client, settings)
    _accepted_draft(
        settings, project.id, scene_id, line_text, "The newly accepted spoken line."
    )
    # Older takes recorded only that an accepted version was used, not which one.
    _take(settings, project, scene_id, line_text, naturalized=True)

    _, checks = _checks(client, project.id)
    assert checks["dialogue"]["ok"] is False
    assert checks["dialogue"]["detail"] == "0/1 tested · 1 still to test"
