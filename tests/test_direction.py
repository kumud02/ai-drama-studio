"""Scene direction fields and lip-sync applicability.

The direction (shot/camera/lighting/continuity) must reach both the still prompt
and the clip's motion prompt, and ``speaks_on_screen`` must decide whether a
missing lip-sync is reported. Backend only, mock data.
"""

from __future__ import annotations

import time

import pytest

from app.models.story import Scene
from app.services import (
    media_service,
    production_service,
    project_store,
    scene_media_service,
    story_service,
)

PROJECT = {
    "title": "Direction Test",
    "idea": "A girl watches a lamp being thrown.",
    "language": "en",
    "aspect_ratio": "9:16",
    "target_duration_sec": 10,
    "style": "cinematic 3D render",
    "audience": "",
}


def _wait(client, job_id: str, timeout: float = 60.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        job = client.get(f"/api/jobs/{job_id}").json()
        if job["status"] in {"completed", "failed", "cancelled"}:
            return job
        time.sleep(0.05)
    raise AssertionError("job did not finish")


def _setup(client, settings, *, speaks: bool | None = None):
    project = client.post("/api/projects", json=PROJECT).json()
    job = _wait(
        client,
        client.post(
            f"/api/projects/{project['id']}/story/generate",
            json={"provider": "mock", "model": "mock", "scene_count": 2},
        ).json()["job_id"],
    )
    assert job["status"] == "completed"
    document = client.get(f"/api/projects/{project['id']}/story").json()["document"]
    scene = document["scenes"][0]
    scene["shot"] = "medium close-up"
    scene["camera"] = "slow handheld push-in"
    scene["lighting"] = "warm lamp key, cool blue rim"
    scene["continuity"] = "the cracked brass lamp stays in her left hand"
    if speaks is not None:
        scene["speaks_on_screen"] = speaks
    saved = client.put(f"/api/projects/{project['id']}/story", json={"document": document})
    assert saved.status_code == 200, saved.text
    stored = project_store.fetch_project(settings, project["id"])
    current = story_service.current_document(settings, stored)
    assert current is not None
    return stored, current


def test_scene_prompt_includes_direction_and_continuity(client, settings):
    project, document = _setup(client, settings)

    prompt = media_service.build_image_prompt(document, document.scenes[0], project)

    assert "shot: medium close-up" in prompt
    assert "camera: slow handheld push-in" in prompt
    assert "lighting: warm lamp key, cool blue rim" in prompt
    assert "Continuity: the cracked brass lamp stays in her left hand." in prompt


def test_clip_prompt_includes_camera_and_shot(client, settings):
    _project, document = _setup(client, settings)
    scene = document.scenes[0]

    prompt = scene_media_service.clip_prompt(scene, {"prompt": "a still of the scene"})

    assert "slow handheld push-in" in prompt
    assert "medium close-up" in prompt
    assert prompt.index("slow handheld push-in") < prompt.index("a still of the scene")


def test_clip_prompt_falls_back_to_the_scene_for_non_english_action():
    scene = Scene(
        id="scene-1",
        action="उसले ढोका खोल्छ।",
        visual_prompt="a woman opens a heavy wooden door, dust in the light",
        emotion="fear",
    )

    prompt = scene_media_service.clip_prompt(scene, None)

    assert "a woman opens a heavy wooden door" in prompt
    assert "expression: fear" in prompt


def test_clip_prompt_drops_internal_character_ids():
    scene = Scene(
        id="scene-2",
        action="उसले हेर्छ।",
        visual_prompt="character-2 (LUCAS, late 20s) looks up from the bench",
    )

    prompt = scene_media_service.clip_prompt(scene, None)

    assert "character-2" not in prompt.lower()
    assert "LUCAS" in prompt


def test_clip_prompt_is_never_empty():
    prompt = scene_media_service.clip_prompt(Scene(id="scene-1"), None)

    assert prompt.strip()


def test_speaks_on_screen_decides_lipsync_applicability(client, settings):
    project, document = _setup(client, settings, speaks=False)

    report = production_service.validate(settings, project, document)
    codes = {
        check["code"]
        for check in report["checks"]
        if check.get("scene_id") == document.scenes[0].id
    }
    assert "missing_lipsync" not in codes
    checklist = production_service.scene_checklist(settings, project, document)
    assert checklist[0]["lipsync"]["status"] == "not_applicable"

    edited = client.get(f"/api/projects/{project.id}/story").json()["document"]
    edited["scenes"][0]["speaks_on_screen"] = True
    assert (
        client.put(f"/api/projects/{project.id}/story", json={"document": edited}).status_code
        == 200
    )
    stored = project_store.fetch_project(settings, project.id)
    current = story_service.current_document(settings, stored)
    assert current is not None

    report = production_service.validate(settings, stored, current)
    codes = {
        check["code"]
        for check in report["checks"]
        if check.get("scene_id") == current.scenes[0].id
    }
    assert "missing_lipsync" in codes
    checklist = production_service.scene_checklist(settings, stored, current)
    assert checklist[0]["lipsync"]["status"] == "missing"


def test_auto_mode_still_infers_lipsync_from_dialogue(client, settings):
    project, document = _setup(client, settings, speaks=None)
    assert document.scenes[0].dialogue  # the mock scene speaks
    report = production_service.validate(settings, project, document)
    assert "missing_lipsync" in {check["code"] for check in report["checks"]}


def _full_media(client, project):
    job = _wait(
        client,
        client.post(
            f"/api/projects/{project.id}/production",
            json={"image_provider": "mock", "video_provider": "mock", "auto_approve": True},
        ).json()["job_id"],
    )
    assert job["status"] == "completed", job


def _approved(settings, project, asset_type: str, scene_id: str) -> list[dict]:
    return [
        asset
        for asset in media_service.list_assets(
            settings, project.id, asset_type=asset_type, scene_id=scene_id
        )
        if asset["status"] == "approved"
    ]


@pytest.mark.slow
def test_direction_edit_stales_the_scene_image_and_clip(client, settings):
    project, document = _setup(client, settings)
    _full_media(client, project)
    scene_id = document.scenes[0].id
    images = _approved(settings, project, "scene_image", scene_id)
    clips = _approved(settings, project, "scene_clip", scene_id)
    assert images and clips

    edited = client.get(f"/api/projects/{project.id}/story").json()["document"]
    edited["scenes"][0]["camera"] = "crane rise over the crowd"
    saved = client.put(f"/api/projects/{project.id}/story", json={"document": edited})
    assert saved.status_code == 200, saved.text

    image = media_service.get_asset(settings, project.id, images[0]["id"])
    clip = media_service.get_asset(settings, project.id, clips[0]["id"])
    assert image["status"] == "stale"
    assert clip["status"] == "stale"

    # The other scene was not touched.
    other = [
        asset
        for asset in media_service.list_assets(settings, project.id, asset_type="scene_image")
        if asset["scene_id"] != scene_id
    ]
    assert other and all(asset["status"] == "approved" for asset in other)


def test_on_screen_scenes_without_direction_only_warn(client, settings):
    project, document = _setup(client, settings)
    edited = client.get(f"/api/projects/{project.id}/story").json()["document"]
    for scene in edited["scenes"]:
        scene["camera"] = ""
        scene["shot"] = ""
    edited["scenes"][1]["speaks_on_screen"] = False
    assert client.put(f"/api/projects/{project.id}/story", json={"document": edited}).status_code == 200

    stored = project_store.fetch_project(settings, project.id)
    current = story_service.current_document(settings, stored)
    assert current is not None
    report = production_service.validate(settings, stored, current)

    on_screen = current.scenes[0].id
    voice_over = current.scenes[1].id
    codes = {(check["code"], check.get("scene_id")) for check in report["checks"]}
    assert ("missing_camera", on_screen) in codes
    assert ("missing_shot", on_screen) in codes
    assert ("missing_camera", voice_over) not in codes
    assert ("missing_shot", voice_over) not in codes

    directional = [
        check
        for check in report["checks"]
        if check["code"] in {"missing_camera", "missing_shot"}
    ]
    assert directional and all(check["severity"] == "warning" for check in directional)
    assert all(check.get("blocks_render") is False for check in directional)
    assert not {check["code"] for check in report["errors"]} & {"missing_camera", "missing_shot"}
