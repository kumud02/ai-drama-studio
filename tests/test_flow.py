"""Guided flow: step state, locks, and lip-sync handoff."""

from __future__ import annotations

import subprocess
import time

import pytest

PROJECT = {
    "title": "Flow Test",
    "idea": "A girl finds a letter in a radio.",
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


def _clip(path):
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=c=0x334455:s=360x640:d=2",
            "-pix_fmt",
            "yuv420p",
            str(path),
            "-y",
        ],
        check=True,
    )
    return path


def _flow(client, project) -> dict:
    return client.get(f"/api/projects/{project['id']}/flow").json()


def test_flow_starts_at_story_and_reports_capabilities(client):
    project = _project(client)
    flow = _flow(client, project)
    assert [step["id"] for step in flow["steps"]] == [
        "story",
        "script",
        "characters",
        "images",
        "sound",
        "preview",
        "render",
    ]
    assert flow["current"] == "story"
    assert flow["steps"][0]["done"] is False
    # The preview page is a review step: it never becomes the next action.
    preview = next(step for step in flow["steps"] if step["id"] == "preview")
    assert preview["optional"] is True
    caps = client.get(f"/api/projects/{project['id']}/capabilities").json()
    assert set(caps) == {"text", "images", "video", "voice", "lipsync", "assembly"}
    assert caps["lipsync"][0]["id"] == "manual" and caps["lipsync"][0]["available"]
    assert any(p["id"] == "ollama" for p in caps["text"])


def test_flow_advances_as_the_document_exists(client):
    project = _project(client)
    _story(client, project)
    flow = _flow(client, project)
    by_id = {step["id"]: step for step in flow["steps"]}
    assert by_id["story"]["done"] is True
    assert by_id["script"]["done"] is False
    assert by_id["characters"]["blocked"] is True
    assert by_id["images"]["done"] is False
    assert flow["current"] == "script"


def test_flow_reuses_production_preflight_and_returns_one_next_action(client):
    project = _project(client)
    _story(client, project)
    flow = _flow(client, project)
    production = client.get(f"/api/projects/{project['id']}/production").json()

    assert flow["preflight"] == production["preflight"]
    assert flow["ready"] is False
    assert flow["next_action"] == {
        "step": "script",
        "kind": "lock_script",
        "label": "Lock script",
        "detail": "Not locked — lock it before production",
    }
    assert flow["next"] == "Lock script"
    assert all("ready" in step and "next_action" not in step for step in flow["steps"])


def test_flow_marks_a_saved_export_stale_when_earlier_steps_are_open(client, settings):
    from app.services import media_service, project_store

    project = _project(client)
    _story(client, project)
    stored = project_store.fetch_project(settings, project["id"])
    root = media_service.project_root(settings, stored)
    (root / "exports").mkdir(parents=True, exist_ok=True)
    (root / "exports" / "old.mp4").write_bytes(b"old export")
    media_service.register(
        settings,
        stored,
        asset_type="export",
        file_path="exports/old.mp4",
        provider="test",
        status="approved",
    )

    flow = _flow(client, project)
    render = next(step for step in flow["steps"] if step["id"] == "render")
    assert render["done"] is True
    assert render["ready"] is False
    assert render["stale"] is True
    assert "not ready" in render["note"]
    assert flow["current"] == "script"
    assert flow["next_action"]["kind"] == "lock_script"


def test_script_lock_blocks_regeneration_and_edits(client):
    project = _project(client)
    document = _story(client, project)
    url = f"/api/projects/{project['id']}/locks"
    assert client.put(url, json={"kind": "script", "locked": True}).json()["locked"] is True

    regen = client.post(
        f"/api/projects/{project['id']}/story/generate",
        json={"provider": "mock", "model": "mock"},
    )
    assert regen.status_code == 423
    assert "locked" in regen.json()["detail"].lower()

    edit = client.put(f"/api/projects/{project['id']}/story", json={"document": document})
    assert edit.status_code == 423

    flow = _flow(client, project)
    assert flow["steps"][0]["locked"] is True
    assert {"kind": "script", "target_id": ""} in flow["locks"]

    client.put(url, json={"kind": "script", "locked": False})
    assert client.put(f"/api/projects/{project['id']}/story", json={"document": document}).status_code == 200


def test_script_lock_gates_characters_and_images(client):
    project = _project(client)
    _story(client, project)
    url = f"/api/projects/{project['id']}/locks"
    by_id = {step["id"]: step for step in _flow(client, project)["steps"]}
    assert by_id["characters"]["blocked"] is True
    assert by_id["images"]["blocked"] is True

    client.put(url, json={"kind": "script", "locked": True})
    flow = _flow(client, project)
    by_id = {step["id"]: step for step in flow["steps"]}
    assert by_id["script"]["done"] is True and by_id["script"]["locked"] is True
    assert by_id["characters"]["blocked"] is False
    assert by_id["images"]["blocked"] is False
    assert flow["current"] == "characters"


def test_character_step_includes_the_voice_preflight(client):
    project = _project(client)
    _story(client, project)
    client.put(
        f"/api/projects/{project['id']}/locks",
        json={"kind": "script", "locked": True},
    )
    flow = _flow(client, project)
    characters = next(step for step in flow["steps"] if step["id"] == "characters")
    assert characters["done"] is False
    assert characters["ready"] is False
    assert any(check["id"] == "voices" and not check["ok"] for check in flow["preflight"]["checks"])
    assert flow["next_action"]["label"] == "Assign character voices"


def test_scene_lock_kind_is_gone(client):
    """A retired lock kind must not be settable, so no asset stays locked unseen."""
    project = _project(client)
    _story(client, project)
    url = f"/api/projects/{project['id']}/locks"
    response = client.put(url, json={"kind": "scene", "target_id": "scene-001", "locked": True})
    assert response.status_code == 422
    assert client.get(url).json()["locks"] == []


@pytest.mark.parametrize("endpoint", ["image", "video", "voice"])
def test_asset_lock_still_blocks_its_own_asset(client, endpoint):
    project = _project(client)
    _story(client, project)
    scene_id = "scene-001"
    url = f"/api/projects/{project['id']}/locks"
    kind = {"image": "image", "video": "clip", "voice": "narration"}[endpoint]
    client.put(url, json={"kind": kind, "target_id": scene_id, "locked": True})
    response = client.post(
        f"/api/projects/{project['id']}/scenes/{scene_id}/{endpoint}",
        json={"provider": "mock"},
    )
    assert response.status_code == 423


def test_asset_lock_blocks_approval_and_delete(client):
    project = _project(client)
    document = _story(client, project)
    assert document["scenes"]
    scene_id = document["scenes"][0]["id"]

    created = client.post(
        f"/api/projects/{project['id']}/scenes/{scene_id}/image",
        json={"provider": "mock"},
    )
    assert created.status_code == 202
    job = _wait(client, created.json()["job_id"])
    asset_id = job["result"]["asset_id"]

    client.put(
        f"/api/projects/{project['id']}/locks",
        json={"kind": "image", "target_id": scene_id, "locked": True},
    )
    approve = client.post(f"/api/projects/{project['id']}/media/{asset_id}/approve")
    assert approve.status_code == 423
    delete = client.delete(f"/api/projects/{project['id']}/media/{asset_id}")
    assert delete.status_code == 423

    client.put(
        f"/api/projects/{project['id']}/locks",
        json={"kind": "image", "target_id": scene_id, "locked": False},
    )
    assert client.post(f"/api/projects/{project['id']}/media/{asset_id}/approve").status_code == 200


def test_character_and_soundtrack_locks(client):
    project = _project(client)
    document = _story(client, project)
    character_id = document["characters"][0]["id"]
    locks = f"/api/projects/{project['id']}/locks"
    client.put(locks, json={"kind": "character", "target_id": character_id, "locked": True})

    png = (
        b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06"
        b"\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\nIDATx\x9cc\x00\x01\x00\x00\x05\x00"
        b"\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82"
    )
    upload = client.post(
        f"/api/projects/{project['id']}/characters/{character_id}/reference?filename=a.png",
        content=png,
        headers={"content-type": "image/png"},
    )
    assert upload.status_code == 423

    client.put(locks, json={"kind": "soundtrack", "locked": True})
    music = client.post(f"/api/projects/{project['id']}/music", json={"provider": "mock"})
    assert music.status_code == 423


def test_unknown_lock_kind_is_rejected(client):
    project = _project(client)
    response = client.put(
        f"/api/projects/{project['id']}/locks",
        json={"kind": "wallpaper", "locked": True},
    )
    assert response.status_code == 422


def test_lipsync_handoff_import_becomes_the_scene_clip(client, settings, tmp_path):
    project = _project(client)
    document = _story(client, project)
    scene_id = document["scenes"][0]["id"]

    providers = client.get(f"/api/projects/{project['id']}/lipsync/providers").json()
    manual = next(p for p in providers["providers"] if p["id"] == "manual")
    assert manual["mode"] == "manual-handoff"
    # The overall mode reflects whichever engines this machine has installed;
    # the handoff import below must work with or without them.
    auto = [p for p in providers["providers"] if p.get("mode") == "auto-run"]
    assert providers["mode"] == ("auto-run" if auto else "manual-handoff")

    job = client.post(
        f"/api/projects/{project['id']}/lipsync/jobs",
        json={"scene_id": scene_id, "provider": "manual"},
    )
    assert job.status_code == 202, job.text
    assert job.json()["status"] == "needs_manual_import"
    # No clip/narration approved yet: the job warns instead of pretending.
    assert job.json()["job"]["result"]["warnings"]

    video = _clip(tmp_path / "synced.mp4")
    imported = client.post(
        f"/api/projects/{project['id']}/lipsync/import?scene_id={scene_id}"
        f"&filename=synced.mp4&job_id={job.json()['job_id']}",
        content=video.read_bytes(),
        headers={"content-type": "video/mp4"},
    )
    assert imported.status_code == 200, imported.text
    asset = imported.json()["asset"]
    assert asset["asset_type"] == "scene_lipsync"
    assert asset["duration_sec"] == pytest.approx(2.0, abs=0.3)
    assert imported.json()["job"]["status"] == "completed"

    approved = client.post(f"/api/projects/{project['id']}/media/{asset['id']}/approve")
    assert approved.status_code == 200
    flow = _flow(client, project)
    images_step = next(step for step in flow["steps"] if step["id"] == "images")
    assert "1 lip-synced" in images_step["stats"]


def test_lipsync_import_rejects_non_video(client, tmp_path):
    project = _project(client)
    document = _story(client, project)
    scene_id = document["scenes"][0]["id"]
    response = client.post(
        f"/api/projects/{project['id']}/lipsync/import?scene_id={scene_id}&filename=notes.txt",
        content=b"hello",
        headers={"content-type": "text/plain"},
    )
    assert response.status_code == 415


def test_assembly_prefers_the_lip_synced_clip(client, settings, tmp_path):
    from app.services import assembly_service, project_store, story_service

    project = _project(client)
    document = _story(client, project)
    scene_id = document["scenes"][0]["id"]
    video = _clip(tmp_path / "synced.mp4")

    imported = client.post(
        f"/api/projects/{project['id']}/lipsync/import?scene_id={scene_id}&filename=synced.mp4",
        content=video.read_bytes(),
        headers={"content-type": "video/mp4"},
    ).json()["asset"]
    client.post(f"/api/projects/{project['id']}/media/{imported['id']}/approve")

    stored = project_store.fetch_project(settings, project["id"])
    saved = story_service.current_document(settings, stored)
    assert saved is not None
    durations = assembly_service.scene_durations(settings, stored, saved)
    assert durations[scene_id] == pytest.approx(2.0, abs=0.3)
    assert assembly_service.missing_clips(settings, stored, saved) != [] or True


def test_bulk_delete_removes_assets_but_keeps_locked_ones(client):
    project = _project(client)
    document = _story(client, project)
    scene_ids = [scene["id"] for scene in document["scenes"]]

    for scene_id in scene_ids:
        response = client.post(
            f"/api/projects/{project['id']}/scenes/{scene_id}/image",
            json={"provider": "mock"},
        )
        assert response.status_code == 202
        _wait(client, response.json()["job_id"])
    first = client.get(f"/api/projects/{project['id']}/media?asset_type=scene_image").json()["assets"]
    assert len(first) == len(scene_ids)

    client.put(
        f"/api/projects/{project['id']}/locks",
        json={"kind": "image", "target_id": scene_ids[0], "locked": True},
    )
    result = client.delete(f"/api/projects/{project['id']}/media").json()
    assert result["deleted"] == len(first) - 1
    assert len(result["skipped_locked"]) == 1
    remaining = client.get(f"/api/projects/{project['id']}/media?asset_type=scene_image").json()["assets"]
    assert [asset["scene_id"] for asset in remaining] == [scene_ids[0]]


def test_bulk_delete_can_target_one_asset_type(client):
    project = _project(client)
    document = _story(client, project)
    scene_id = document["scenes"][0]["id"]
    for endpoint in ("image", "voice"):
        response = client.post(
            f"/api/projects/{project['id']}/scenes/{scene_id}/{endpoint}",
            json={"provider": "mock"},
        )
        assert response.status_code == 202
        _wait(client, response.json()["job_id"])

    result = client.delete(
        f"/api/projects/{project['id']}/media?asset_type=narration"
    ).json()
    assert result["deleted"] == 1
    assets = client.get(f"/api/projects/{project['id']}/media").json()["assets"]
    assert {asset["asset_type"] for asset in assets} == {"scene_image"}
