import subprocess
import time
from dataclasses import replace

from fastapi.testclient import TestClient

from app.main import create_app
from app.models.story import Scene, StoryCharacter, StoryDocument
from app.services import ffmpeg_service, media_service

PROJECT = {
    "title": "The Last Bus",
    "idea": "A student misses the last bus and walks home with a stranger.",
    "language": "en",
    "aspect_ratio": "9:16",
    "target_duration_sec": 10,
    "style": "cinematic animated drama",
    "audience": "",
}


def _project(client) -> dict:
    response = client.post("/api/projects", json=PROJECT)
    assert response.status_code == 201, response.text
    return response.json()


def _wait(client, job_id: str, timeout: float = 30.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        job = client.get(f"/api/jobs/{job_id}").json()
        if job["status"] in {"completed", "failed", "cancelled"}:
            return job
        time.sleep(0.05)
    raise AssertionError("job did not finish")


def _story(client, project) -> dict:
    response = client.post(
        f"/api/projects/{project['id']}/story/generate",
        json={"model": "mock", "scene_count": 3},
    )
    job = _wait(client, response.json()["job_id"])
    assert job["status"] == "completed", job
    return client.get(f"/api/projects/{project['id']}/story").json()["document"]


def _make_image(client, project, scene_id) -> dict:
    response = client.post(
        f"/api/projects/{project['id']}/scenes/{scene_id}/image", json={"provider": "mock"}
    )
    assert response.status_code == 202, response.text
    job = _wait(client, response.json()["job_id"])
    assert job["status"] == "completed", job
    asset_id = job["result"]["asset_id"]
    assets = client.get(
        f"/api/projects/{project['id']}/media?scene_id={scene_id}"
    ).json()["assets"]
    return next(asset for asset in assets if asset["id"] == asset_id)


def test_mock_scene_image_is_written_served_and_story_is_untouched(client, settings):
    project = _project(client)
    document = _story(client, project)
    scene_id = document["scenes"][0]["id"]

    asset = _make_image(client, project, scene_id)
    assert asset["asset_type"] == "scene_image"
    assert asset["status"] == "ready"
    assert asset["prompt"]

    path = settings.projects_dir / project["dir_name"] / asset["file_path"]
    assert path.is_file() and path.suffix == ".png"
    prompt_file = settings.projects_dir / project["dir_name"] / "scenes" / scene_id / "prompt.txt"
    assert prompt_file.is_file()

    served = client.get(asset["url"])
    assert served.status_code == 200
    assert served.headers["content-type"].startswith("image/png")

    # Generating media never rewrites the story.
    versions = client.get(f"/api/projects/{project['id']}/story/versions").json()
    assert len(versions) == 1


def test_approval_replaces_previous_approved_image(client):
    project = _project(client)
    document = _story(client, project)
    scene_id = document["scenes"][0]["id"]

    first = _make_image(client, project, scene_id)
    second = _make_image(client, project, scene_id)
    assert first["id"] != second["id"]

    approved_first = client.post(f"/api/projects/{project['id']}/media/{first['id']}/approve").json()
    assert approved_first["status"] == "approved"

    approved_second = client.post(f"/api/projects/{project['id']}/media/{second['id']}/approve").json()
    assert approved_second["status"] == "approved"

    assets = client.get(f"/api/projects/{project['id']}/media?scene_id={scene_id}").json()["assets"]
    statuses = {asset["id"]: asset["status"] for asset in assets}
    assert statuses[first["id"]] == "ready"
    assert statuses[second["id"]] == "approved"


def test_clip_prompt_is_readable_and_can_be_overridden(client):
    project = _project(client)
    document = _story(client, project)
    scene_id = document["scenes"][0]["id"]
    base = f"/api/projects/{project['id']}/scenes/{scene_id}"

    empty = client.get(f"{base}/clip-prompt")
    assert empty.status_code == 200, empty.text
    assert empty.json()["has_image"] is False

    asset = _make_image(client, project, scene_id)
    client.post(f"/api/projects/{project['id']}/media/{asset['id']}/approve")

    preview = client.get(f"{base}/clip-prompt?provider=mock").json()
    assert preview["has_image"] is True
    assert preview["duration_sec"] > 0
    # The panel shows exactly what the clip engine would be told.
    assert asset["prompt"][:40] in preview["prompt"]

    typed = "Camera slowly pushes in as the lamp flame flickers."
    response = client.post(f"{base}/video", json={"provider": "mock", "prompt": typed})
    assert response.status_code == 202, response.text
    job = _wait(client, response.json()["job_id"])
    assert job["status"] == "completed", job
    clips = client.get(
        f"/api/projects/{project['id']}/media?scene_id={scene_id}&asset_type=scene_clip"
    ).json()["assets"]
    assert clips[0]["prompt"] == typed


def test_clip_requires_an_approved_image(client, settings):
    project = _project(client)
    document = _story(client, project)
    scene_id = document["scenes"][0]["id"]

    blocked = client.post(
        f"/api/projects/{project['id']}/scenes/{scene_id}/video", json={"provider": "mock"}
    )
    assert blocked.status_code == 409

    asset = _make_image(client, project, scene_id)
    client.post(f"/api/projects/{project['id']}/media/{asset['id']}/approve")

    response = client.post(
        f"/api/projects/{project['id']}/scenes/{scene_id}/video", json={"provider": "mock"}
    )
    assert response.status_code == 202
    job = _wait(client, response.json()["job_id"])
    assert job["status"] == "completed", job
    assert job["result"]["provider"] == "mock"

    clips = client.get(
        f"/api/projects/{project['id']}/media?scene_id={scene_id}&asset_type=scene_clip"
    ).json()["assets"]
    assert len(clips) == 1
    clip = clips[0]
    clip_path = settings.projects_dir / project["dir_name"] / clip["file_path"]
    assert clip_path.is_file()
    info = ffmpeg_service.probe(clip_path)
    assert info["video_codec"] == "h264"
    assert info["duration_sec"] and info["duration_sec"] > 1
    assert (info["width"], info["height"]) == (1080, 1920)


def test_clip_is_long_enough_for_the_scenes_recording(client, settings, tmp_path):
    project = _project(client)
    document = _story(client, project)
    scene_id = document["scenes"][0]["id"]
    asset = _make_image(client, project, scene_id)
    client.post(f"/api/projects/{project['id']}/media/{asset['id']}/approve")

    take = tmp_path / "take.wav"
    subprocess.run(
        [
            "ffmpeg", "-v", "error", "-f", "lavfi",
            "-i", "anullsrc=r=48000:cl=stereo", "-t", "8",
            "-c:a", "pcm_s16le", str(take),
        ],
        check=True,
    )
    uploaded = client.post(
        f"/api/projects/{project['id']}/scenes/{scene_id}/voice/upload?filename=take.wav",
        content=take.read_bytes(),
        headers={"Content-Type": "audio/wav"},
    )
    assert uploaded.status_code == 200, uploaded.text

    base = f"/api/projects/{project['id']}/scenes/{scene_id}"
    preview = client.get(f"{base}/clip-prompt?provider=mock").json()
    assert preview["duration_sec"] >= 8.3

    job = _wait(client, client.post(f"{base}/video", json={"provider": "mock"}).json()["job_id"])
    assert job["status"] == "completed", job
    clip = client.get(
        f"/api/projects/{project['id']}/media?scene_id={scene_id}&asset_type=scene_clip"
    ).json()["assets"][0]
    assert clip["duration_sec"] >= 8.3
    info = ffmpeg_service.probe(settings.projects_dir / project["dir_name"] / clip["file_path"])
    assert info["duration_sec"] >= 8.3


def test_stage_advances_when_every_scene_has_an_approved_image(client):
    project = _project(client)
    document = _story(client, project)
    for scene in document["scenes"]:
        asset = _make_image(client, project, scene["id"])
        client.post(f"/api/projects/{project['id']}/media/{asset['id']}/approve")
    assert client.get(f"/api/projects/{project['id']}").json()["stage"] == "IMAGES_READY"


def test_unavailable_provider_is_rejected_clearly(client):
    project = _project(client)
    document = _story(client, project)
    scene_id = document["scenes"][0]["id"]
    response = client.post(
        f"/api/projects/{project['id']}/scenes/{scene_id}/image",
        json={"provider": "not-an-engine"},
    )
    assert response.status_code == 409
    assert "not available" in response.json()["detail"]


def test_character_reference_upload_and_validation(client, settings, tmp_path):
    project = _project(client)
    document = _story(client, project)
    character_id = document["characters"][0]["id"]

    png = tmp_path / "ref.png"
    ffmpeg_service.run(
        [
            "-y",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "gradients=s=256x256:c0=0x203040:c1=0x6080a0:d=1",
            "-frames:v",
            "1",
            str(png),
        ]
    )

    response = client.post(
        f"/api/projects/{project['id']}/characters/{character_id}/reference?filename=ref.png",
        content=png.read_bytes(),
        headers={"content-type": "image/png"},
    )
    assert response.status_code == 200, response.text
    asset = response.json()
    assert asset["asset_type"] == "character_reference"
    assert asset["status"] == "approved"
    assert asset["character_id"] == character_id

    bad_type = client.post(
        f"/api/projects/{project['id']}/characters/{character_id}/reference?filename=script.sh",
        content=b"#!/bin/sh\necho hi",
        headers={"content-type": "application/octet-stream"},
    )
    assert bad_type.status_code == 415

    not_an_image = client.post(
        f"/api/projects/{project['id']}/characters/{character_id}/reference?filename=fake.png",
        content=b"not really a png",
        headers={"content-type": "image/png"},
    )
    assert not_an_image.status_code == 415


def test_oversized_upload_is_refused(settings):
    small = replace(settings, max_upload_mb=1)
    client = TestClient(create_app(small), base_url="http://127.0.0.1")
    project = _project(client)
    document = _story(client, project)
    character_id = document["characters"][0]["id"]

    response = client.post(
        f"/api/projects/{project['id']}/characters/{character_id}/reference?filename=big.png",
        content=b"0" * (1024 * 1024 + 10),
        headers={"content-type": "image/png"},
    )
    assert response.status_code == 413


def test_media_files_cannot_escape_the_project(client):
    project = _project(client)
    for path in (
        f"/media/{project['id']}/%2e%2e%2f%2e%2e%2fetc%2fpasswd",
        f"/media/{project['id']}/../app.db",
        f"/media/{project['id']}/story/nope.png",
    ):
        assert client.get(path).status_code == 404, path


def test_image_prompt_includes_character_consistency():
    document = StoryDocument(
        title="t",
        characters=[
            StoryCharacter(
                id="character-1",
                name="Maya",
                age="9 years old",
                gender="girl",
                appearance="short black hair, round face",
                clothing="blue school uniform",
            )
        ],
        scenes=[Scene(id="scene-001", characters=["character-1"], visual_prompt="A bus stop at night")],
    )
    project = type("P", (), {"style": "cinematic animated drama", "aspect_ratio": "9:16"})
    prompt = media_service.build_image_prompt(document, document.scenes[0], project)
    assert prompt.startswith("A bus stop at night")
    assert "Character consistency" in prompt
    assert "Maya" in prompt and "blue school uniform" in prompt
    # The profile's age and gender keep a child from being drawn as an adult.
    assert "9 years old" in prompt and "girl" in prompt
    assert "9:16" in prompt


def test_batch_image_job_draws_every_scene_once(client):
    project = _project(client)
    document = _story(client, project)
    started = client.post(
        f"/api/projects/{project['id']}/images", json={"provider": "mock"}
    )
    assert started.status_code == 202, started.text
    queued = started.json()
    assert len(queued["scene_ids"]) == len(document["scenes"])
    job = _wait(client, queued["job_id"], timeout=120)
    assert job["status"] == "completed", job
    assert job["result"]["count"] == len(document["scenes"])

    images = client.get(
        f"/api/projects/{project['id']}/media?asset_type=scene_image"
    ).json()["assets"]
    assert len({asset["scene_id"] for asset in images}) == len(document["scenes"])

    # Everything is drawn, so a second batch has nothing to do.
    again = client.post(
        f"/api/projects/{project['id']}/images",
        json={"provider": "mock", "only_missing": True},
    )
    assert again.status_code == 409, again.text


def test_image_prompt_drops_non_latin_descriptors():
    """Devanagari metadata is noise to CLIP and must not reach the prompt."""
    document = StoryDocument(
        title="t",
        characters=[
            StoryCharacter(
                id="character-1",
                name="विवेक",
                appearance="२८ वर्षीय, गोरो वर्णका",
                clothing="गाढा निलो टी-शर्ट",
            )
        ],
        scenes=[
            Scene(
                id="scene-001",
                characters=["character-1"],
                visual_prompt="CLOSE-UP of three friends at a pub, warm light",
            )
        ],
    )
    project = type("P", (), {"style": "cinematic animated drama", "aspect_ratio": "9:16"})
    prompt = media_service.build_image_prompt(document, document.scenes[0], project)
    assert prompt.startswith("CLOSE-UP of three friends at a pub, warm light")
    assert "विवेक" not in prompt
    assert "गाढा निलो" not in prompt
    assert "Character consistency" not in prompt
