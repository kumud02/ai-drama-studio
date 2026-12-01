"""Pre-export validation, the render gate and post-render verification.

Mock providers only: no model runs, no real assets are touched.
"""

from __future__ import annotations

import time

import pytest

PROJECT = {
    "title": "Validation Test",
    "idea": "A girl repairs a broken lamp.",
    "language": "en",
    "aspect_ratio": "9:16",
    "target_duration_sec": 10,
    "style": "cinematic animated drama",
    "audience": "",
}


def _wait(client, job_id: str, timeout: float = 180.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        job = client.get(f"/api/jobs/{job_id}").json()
        if job["status"] in {"completed", "failed", "cancelled"}:
            return job
        time.sleep(0.1)
    raise AssertionError(f"job {job_id} did not finish")


def _project(client) -> dict:
    return client.post("/api/projects", json=PROJECT).json()


def _story(client, project, scenes: int = 2) -> dict:
    job = _wait(
        client,
        client.post(
            f"/api/projects/{project['id']}/story/generate",
            json={"provider": "mock", "model": "mock", "scene_count": scenes},
        ).json()["job_id"],
    )
    assert job["status"] == "completed"
    return client.get(f"/api/projects/{project['id']}/story").json()["document"]


def _approve(client, project, job: dict) -> dict:
    assert job["status"] == "completed", job
    response = client.post(
        f"/api/projects/{project['id']}/media/{job['result']['asset_id']}/approve"
    )
    assert response.status_code == 200, response.text
    return response.json()


def _media(client, project, document) -> None:
    for scene in document["scenes"]:
        image = _approve(
            client,
            project,
            _wait(
                client,
                client.post(
                    f"/api/projects/{project['id']}/scenes/{scene['id']}/image",
                    json={"provider": "mock"},
                ).json()["job_id"],
            ),
        )
        assert image["asset_type"] == "scene_image"
        _approve(
            client,
            project,
            _wait(
                client,
                client.post(
                    f"/api/projects/{project['id']}/scenes/{scene['id']}/video",
                    json={"provider": "mock"},
                ).json()["job_id"],
            ),
        )
        _approve(
            client,
            project,
            _wait(
                client,
                client.post(
                    f"/api/projects/{project['id']}/scenes/{scene['id']}/voice",
                    json={"provider": "mock"},
                ).json()["job_id"],
            ),
        )


def _codes(report: dict, severity: str | None = None) -> set[str]:
    checks = report["checks"] if severity is None else report[severity]
    return {check["code"] for check in checks}


def test_validate_reports_missing_media_and_references(client):
    project = _project(client)
    _story(client, project)

    report = client.get(f"/api/projects/{project['id']}/validate").json()

    assert report["render_ok"] is False
    assert {"missing_image", "missing_clip"} <= _codes(report)
    assert "missing_reference" in _codes(report)
    assert {"missing_voice", "missing_subtitle", "missing_music"} <= _codes(report, "warnings")
    assert all(check["message"] for check in report["checks"])
    clip_check = next(
        check for check in report["checks"] if check["code"] == "missing_clip"
    )
    assert clip_check["blocks_render"] is True
    assert clip_check["scene_id"]


@pytest.mark.slow
def test_validate_passes_when_every_scene_has_approved_media(client):
    project = _project(client)
    document = _story(client, project)
    _media(client, project, document)

    report = client.get(f"/api/projects/{project['id']}/validate").json()

    assert report["render_ok"] is True
    assert "missing_clip" not in _codes(report)
    assert "missing_image" not in _codes(report)
    assert "missing_voice" not in _codes(report)
    # A reference sheet is still open, but it is not an export blocker.
    reference = next(
        check for check in report["checks"] if check["code"] == "missing_reference"
    )
    assert reference["blocks_render"] is False


def test_render_is_gated_with_actionable_errors(client):
    project = _project(client)
    _story(client, project)

    response = client.post(f"/api/projects/{project['id']}/render")

    assert response.status_code == 409
    detail = response.json()["detail"].lower()
    assert "approve a clip" in detail and "scene-001" in detail
    # allow_partial never bypasses missing clips: there is nothing to assemble.
    partial = client.post(
        f"/api/projects/{project['id']}/render", json={"allow_partial": True}
    )
    assert partial.status_code == 409


@pytest.mark.slow
def test_partial_export_is_labelled_and_verified(client):
    project = _project(client)
    document = _story(client, project)
    _media(client, project, document)

    started = client.post(
        f"/api/projects/{project['id']}/render", json={"allow_partial": True}
    )
    assert started.status_code == 202, started.text
    assert started.json()["partial"] is True
    assert started.json()["warnings"]

    job = _wait(client, started.json()["job_id"])
    assert job["status"] == "completed", job
    verification = job["result"]["verification"]
    assert verification["ok"] is True, verification
    assert verification["duration_sec"] and verification["duration_sec"] > 1
    assert (verification["width"], verification["height"]) == (1080, 1920)
    assert verification["video_codec"] == "h264"

    exports = client.get(f"/api/projects/{project['id']}/exports").json()["exports"]
    assert exports[0]["settings"]["partial"] is True
    assert exports[0]["settings"]["verification"]["ok"] is True


@pytest.mark.slow
def test_style_change_stales_media_and_blocks_render_until_redrawn(client):
    project = _project(client)
    document = _story(client, project)
    _media(client, project, document)

    assert (
        client.patch(
            f"/api/projects/{project['id']}", json={"style": "watercolor storybook"}
        ).status_code
        == 200
    )
    report = client.get(f"/api/projects/{project['id']}/validate").json()
    codes = _codes(report)
    assert "stale_image" in codes
    assert "missing_clip" in codes
    stale = next(check for check in report["checks"] if check["code"] == "stale_image")
    assert "out of date" in stale["message"]
    assert report["render_ok"] is False

    response = client.post(f"/api/projects/{project['id']}/render")
    assert response.status_code == 409


def test_production_status_exposes_the_per_scene_checklist(client):
    project = _project(client)
    _story(client, project)

    data = client.get(f"/api/projects/{project['id']}/production").json()

    assert data["run"] is None
    rows = data["checklist"]
    assert len(rows) == 2
    first = rows[0]
    assert first["image"]["status"] == "missing"
    assert first["clip"]["status"] == "missing"
    assert {"image", "clip"} <= set(first["blockers"])
    assert data["validation"]["render_ok"] is False


@pytest.mark.slow
def test_checklist_marks_approved_media_and_lipsync_is_optional(client):
    project = _project(client)
    document = _story(client, project)
    _media(client, project, document)

    data = client.get(f"/api/projects/{project['id']}/production").json()

    rows = data["checklist"]
    for row in rows:
        assert row["image"]["status"] == "approved"
        assert row["clip"]["status"] == "approved"
        assert row["voice"]["status"] == "approved"
        assert row["blockers"] == []
        assert row["lipsync"]["status"] in {"missing", "not_applicable"}
    assert data["validation"]["render_ok"] is True
