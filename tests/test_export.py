import subprocess
import time

import pytest

from app.services import ffmpeg_service

# Every test here renders a real MP4 with FFmpeg, so the fast loop skips them.
pytestmark = pytest.mark.slow

PROJECT = {
    "title": "The Last Bus",
    "idea": "A student misses the last bus and walks home with a stranger.",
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


def _prepare(client, scenes=2) -> dict:
    project = client.post("/api/projects", json=PROJECT).json()
    story_job = _wait(
        client,
        client.post(
            f"/api/projects/{project['id']}/story/generate",
            json={"model": "mock", "scene_count": scenes},
        ).json()["job_id"],
    )
    assert story_job["status"] == "completed"
    document = client.get(f"/api/projects/{project['id']}/story").json()["document"]

    for scene in document["scenes"]:
        image_job = _wait(
            client,
            client.post(
                f"/api/projects/{project['id']}/scenes/{scene['id']}/image",
                json={"provider": "mock"},
            ).json()["job_id"],
        )
        assert image_job["status"] == "completed", image_job
        client.post(
            f"/api/projects/{project['id']}/media/{image_job['result']['asset_id']}/approve"
        )

        clip_job = _wait(
            client,
            client.post(
                f"/api/projects/{project['id']}/scenes/{scene['id']}/video",
                json={"provider": "mock"},
            ).json()["job_id"],
        )
        assert clip_job["status"] == "completed", clip_job
        client.post(
            f"/api/projects/{project['id']}/media/{clip_job['result']['asset_id']}/approve"
        )

        voice_job = _wait(
            client,
            client.post(
                f"/api/projects/{project['id']}/scenes/{scene['id']}/voice",
                json={"provider": "mock"},
            ).json()["job_id"],
        )
        assert voice_job["status"] == "completed", voice_job
        client.post(
            f"/api/projects/{project['id']}/media/{voice_job['result']['asset_id']}/approve"
        )

    return project


def test_render_holds_the_frame_for_a_narration_longer_than_the_clip(
    client, settings, tmp_path
):
    """A take that outlasts its clip is heard in full: the picture holds its
    last frame instead of cutting the voice or letting it run into the next
    scene."""
    project = _prepare(client, scenes=1)
    document = client.get(f"/api/projects/{project['id']}/story").json()["document"]
    scene = document["scenes"][0]

    take = tmp_path / "long.wav"
    subprocess.run(
        [
            "ffmpeg", "-v", "error", "-f", "lavfi",
            "-i", "anullsrc=r=48000:cl=stereo", "-t", "8",
            "-c:a", "pcm_s16le", str(take),
        ],
        check=True,
    )
    uploaded = client.post(
        f"/api/projects/{project['id']}/scenes/{scene['id']}/voice/upload?filename=long.wav",
        content=take.read_bytes(),
        headers={"Content-Type": "audio/wav"},
    )
    assert uploaded.status_code == 200, uploaded.text
    assert uploaded.json()["status"] == "approved"

    started = client.post(f"/api/projects/{project['id']}/render")
    assert started.status_code == 202, started.text
    job = _wait(client, started.json()["job_id"])
    assert job["status"] == "completed", job
    path = settings.projects_dir / project["dir_name"] / job["result"]["file_path"]
    info = ffmpeg_service.probe(path)
    # The 8 s take is not cut to the ~5 s clip.
    assert info["duration_sec"] >= 7.8
    assert job["result"]["duration_sec"] >= 7.8


def test_render_produces_a_playable_mp4(client, settings):
    project = _prepare(client, scenes=2)

    started = client.post(f"/api/projects/{project['id']}/render")
    assert started.status_code == 202, started.text
    job = _wait(client, started.json()["job_id"])
    assert job["status"] == "completed", job
    result = job["result"]
    assert result["scenes"] == 2
    assert result["duration_sec"] and result["duration_sec"] > 1
    assert result["size_bytes"] > 0

    path = settings.projects_dir / project["dir_name"] / result["file_path"]
    assert path.is_file() and path.suffix == ".mp4"
    assert path.parent.name == "exports"

    info = ffmpeg_service.probe(path)
    assert info["video_codec"] == "h264"
    assert info["audio_codec"] == "aac"
    assert info["subtitle_codec"] == "mov_text"
    assert (info["width"], info["height"]) == (1080, 1920)
    # Two speech-length clips concatenated (the mock scene text is the floor).
    clips = client.get(
        f"/api/projects/{project['id']}/media?asset_type=scene_clip"
    ).json()["assets"]
    assert info["duration_sec"] >= sum(float(clip["duration_sec"] or 0) for clip in clips) - 0.4

    # Subtitle sidecar next to the export.
    assert path.with_suffix(".srt").is_file()

    assert client.get(f"/api/projects/{project['id']}").json()["stage"] == "COMPLETED"

    exports = client.get(f"/api/projects/{project['id']}/exports").json()["exports"]
    assert len(exports) == 1
    assert exports[0]["asset_type"] == "export"
    served = client.get(exports[0]["url"])
    assert served.status_code == 200
    assert served.headers["content-type"].startswith("video/mp4")

    # The export's combined subtitles are registered as their own asset.
    sidecar = result["file_path"].rsplit(".", 1)[0] + ".srt"
    subtitles = client.get(
        f"/api/projects/{project['id']}/media?asset_type=subtitle"
    ).json()["assets"]
    assert any(asset["file_path"] == sidecar for asset in subtitles)

    # Deleting the rendered video removes the MP4, its subtitle sidecar and
    # the subtitle record that pointed at it.
    deleted = client.delete(
        f"/api/projects/{project['id']}/media/{exports[0]['id']}"
    )
    assert deleted.status_code == 204
    assert not path.exists()
    assert not path.with_suffix(".srt").exists()
    subtitles = client.get(
        f"/api/projects/{project['id']}/media?asset_type=subtitle"
    ).json()["assets"]
    assert all(asset["file_path"] != sidecar for asset in subtitles)
    assert client.get(f"/api/projects/{project['id']}/exports").json()["exports"] == []


def test_render_requires_approved_clips(client):
    project = client.post("/api/projects", json=PROJECT).json()
    _wait(
        client,
        client.post(
            f"/api/projects/{project['id']}/story/generate",
            json={"model": "mock", "scene_count": 2},
        ).json()["job_id"],
    )
    response = client.post(f"/api/projects/{project['id']}/render")
    assert response.status_code == 409
    assert "approve a clip" in response.json()["detail"].lower()


def test_second_render_keeps_both_exports(client):
    project = _prepare(client, scenes=2)
    first = _wait(client, client.post(f"/api/projects/{project['id']}/render").json()["job_id"])
    assert first["status"] == "completed", first
    second = _wait(client, client.post(f"/api/projects/{project['id']}/render").json()["job_id"])
    assert second["status"] == "completed", second
    assert first["result"]["file_path"] != second["result"]["file_path"]
    assert len(client.get(f"/api/projects/{project['id']}/exports").json()["exports"]) == 2


def test_render_uses_hand_edited_scene_subtitles(client, settings):
    """Edits made in the scene panel reach the exported MP4's subtitle track.

    The scene preview and the whole-story SRT already prefer an edited SRT; the
    final render used to regenerate from the script and silently drop the edit.
    """
    project = _prepare(client, scenes=1)
    document = client.get(f"/api/projects/{project['id']}/story").json()["document"]
    scene = document["scenes"][0]
    edited = (
        "1\n00:00:00,400 --> 00:00:02,400\nCustom edited line\n\n"
        "2\n00:00:02,500 --> 00:00:04,000\nSecond edited line\n"
    )
    saved = client.put(
        f"/api/projects/{project['id']}/scenes/{scene['id']}/subtitles",
        json={"text": edited},
    )
    assert saved.status_code == 200, saved.text

    started = client.post(f"/api/projects/{project['id']}/render")
    assert started.status_code == 202, started.text
    job = _wait(client, started.json()["job_id"])
    assert job["status"] == "completed", job
    srt = (
        settings.projects_dir
        / project["dir_name"]
        / job["result"]["file_path"].replace(".mp4", ".srt")
    )
    text = srt.read_text(encoding="utf-8")
    assert "Custom edited line" in text
    assert "Second edited line" in text
    assert scene["dialogue"][0]["text"] not in text
    assert text.count("-->") == 2


def test_render_without_spoken_text_skips_the_subtitle_track(client, settings):
    """A film with no dialogue or narration still exports.

    FFmpeg rejects an empty SRT input, so a silent script used to fail the whole
    render at the subtitle step.
    """
    project = client.post("/api/projects", json=PROJECT).json()
    _wait(
        client,
        client.post(
            f"/api/projects/{project['id']}/story/generate",
            json={"model": "mock", "scene_count": 1},
        ).json()["job_id"],
    )
    document = client.get(f"/api/projects/{project['id']}/story").json()["document"]
    for scene in document["scenes"]:
        scene["dialogue"] = []
        scene["narration"] = ""
    saved = client.put(
        f"/api/projects/{project['id']}/story", json={"document": document}
    )
    assert saved.status_code == 200, saved.text
    document = saved.json()["document"]

    for scene in document["scenes"]:
        image_job = _wait(
            client,
            client.post(
                f"/api/projects/{project['id']}/scenes/{scene['id']}/image",
                json={"provider": "mock"},
            ).json()["job_id"],
        )
        assert image_job["status"] == "completed", image_job
        client.post(
            f"/api/projects/{project['id']}/media/{image_job['result']['asset_id']}/approve"
        )
        clip_job = _wait(
            client,
            client.post(
                f"/api/projects/{project['id']}/scenes/{scene['id']}/video",
                json={"provider": "mock"},
            ).json()["job_id"],
        )
        assert clip_job["status"] == "completed", clip_job
        client.post(
            f"/api/projects/{project['id']}/media/{clip_job['result']['asset_id']}/approve"
        )

    started = client.post(f"/api/projects/{project['id']}/render")
    assert started.status_code == 202, started.text
    job = _wait(client, started.json()["job_id"])
    assert job["status"] == "completed", job
    path = settings.projects_dir / project["dir_name"] / job["result"]["file_path"]
    info = ffmpeg_service.probe(path)
    assert info["video_codec"] == "h264"
    assert info["has_audio"]
    assert not info.get("subtitle_codec")
    assert not path.with_suffix(".srt").exists()
