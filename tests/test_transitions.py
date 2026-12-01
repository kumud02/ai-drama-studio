"""Cinematic joins: clamps, subtitle offsets and a real two-scene render."""

import time

import pytest

from app.models.story import DialogueLine, Scene, StoryCharacter, StoryDocument
from app.services import assembly_service, ffmpeg_service, subtitle_service

PROJECT = {
    "title": "Two Beats",
    "idea": "Two people meet at a bus stop.",
    "language": "en",
    "aspect_ratio": "9:16",
    "target_duration_sec": 10,
    "style": "cinematic realistic drama",
    "audience": "",
}


def _wait(client, job_id: str, timeout: float = 240.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        job = client.get(f"/api/jobs/{job_id}").json()
        if job["status"] in {"completed", "failed", "cancelled"}:
            return job
        time.sleep(0.1)
    raise AssertionError(f"job {job_id} did not finish")


def test_unknown_transition_falls_back_to_a_cut():
    assert assembly_service.normalise_transition("") == "cut"
    assert assembly_service.normalise_transition("star-wipe") == "cut"
    assert assembly_service.normalise_transition("Dissolve") == "dissolve"


def test_overlap_never_swallows_a_short_scene():
    assert assembly_service.transition_seconds("cut", None, 5.0) == 0.0
    assert assembly_service.transition_seconds("dissolve", None, 5.0) == 0.6
    # A 1 s scene can only give 40% of itself to the blend.
    assert assembly_service.transition_seconds("dissolve", 1.2, 1.0) == 0.4
    assert assembly_service.transition_seconds("dissolve", 9.0, 5.0) == 1.5


def test_subtitles_follow_the_real_scene_starts():
    document = StoryDocument(
        title="T",
        language="en",
        characters=[StoryCharacter(id="riya", name="Riya", role="lead")],
        scenes=[
            Scene(
                id="scene-001",
                title="One",
                location="",
                action="",
                narration="First beat.",
                dialogue=[],
                visual_prompt="",
            ),
            Scene(
                id="scene-002",
                title="Two",
                location="",
                action="",
                narration="",
                dialogue=[DialogueLine(character_id="riya", text="Second beat.")],
                visual_prompt="",
            ),
        ],
    )
    # The second scene starts 4.4 s in because a 0.6 s dissolve overlaps the cut.
    srt = subtitle_service.document_srt(
        document,
        {"scene-001": 5.0, "scene-002": 5.0},
        {},
        start_overrides={"scene-001": 0.0, "scene-002": 4.4},
    )
    assert "00:00:00,000 --> 00:00:05,000" in srt
    assert "00:00:04,400 --> 00:00:09,400" in srt


def _prepare_two_scenes(client) -> dict:
    project = client.post("/api/projects", json=PROJECT).json()
    _wait(
        client,
        client.post(
            f"/api/projects/{project['id']}/story/generate",
            json={"model": "mock", "scene_count": 2},
        ).json()["job_id"],
    )
    document = client.get(f"/api/projects/{project['id']}/story").json()["document"]
    for scene in document["scenes"]:
        image = _wait(
            client,
            client.post(
                f"/api/projects/{project['id']}/scenes/{scene['id']}/image",
                json={"provider": "mock"},
            ).json()["job_id"],
        )
        client.post(
            f"/api/projects/{project['id']}/media/{image['result']['asset_id']}/approve"
        )
        clip = _wait(
            client,
            client.post(
                f"/api/projects/{project['id']}/scenes/{scene['id']}/video",
                json={"provider": "mock"},
            ).json()["job_id"],
        )
        client.post(
            f"/api/projects/{project['id']}/media/{clip['result']['asset_id']}/approve"
        )
        voice = _wait(
            client,
            client.post(
                f"/api/projects/{project['id']}/scenes/{scene['id']}/voice",
                json={"provider": "mock"},
            ).json()["job_id"],
        )
        client.post(
            f"/api/projects/{project['id']}/media/{voice['result']['asset_id']}/approve"
        )
    return project


@pytest.mark.slow
def test_render_with_dissolve_shortens_the_film_and_records_the_join(client, settings):
    project = _prepare_two_scenes(client)

    started = client.post(
        f"/api/projects/{project['id']}/render",
        json={"transition": "dissolve", "transition_sec": 0.6},
    )
    assert started.status_code == 202, started.text
    assert started.json()["transition"] == "dissolve"

    job = _wait(client, started.json()["job_id"])
    assert job["status"] == "completed", job
    result = job["result"]
    path = settings.projects_dir / project["dir_name"] / result["file_path"]
    info = ffmpeg_service.probe(path)

    assert info["subtitle_codec"] == "mov_text"
    assert info["audio_codec"] == "aac"
    # Every shot covers its voice (plus the 0.6 s blend and a breath), and the
    # dissolve takes 0.6 s off the total.
    document = client.get(f"/api/projects/{project['id']}/story").json()["document"]
    shots = []
    for scene in document["scenes"]:
        clip = client.get(
            f"/api/projects/{project['id']}/media?scene_id={scene['id']}"
            "&asset_type=scene_clip"
        ).json()["assets"][0]
        narration = client.get(
            f"/api/projects/{project['id']}/media?scene_id={scene['id']}"
            "&asset_type=narration"
        ).json()["assets"][0]
        shots.append(
            max(float(clip["duration_sec"]), float(narration["duration_sec"]) + 0.75)
        )
    assert info["duration_sec"] == pytest.approx(sum(shots) - 0.6, abs=0.3)

    asset = client.get(f"/api/projects/{project['id']}/exports").json()["exports"][0]
    assert asset["settings"]["transition"] == "dissolve"
    assert asset["settings"]["transition_sec"] == 0.6
