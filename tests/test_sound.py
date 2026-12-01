import time

import pytest

from app.services import ffmpeg_service

PROJECT = {
    "title": "The Last Bus",
    "idea": "A student misses the last bus and walks home with a stranger.",
    "language": "en",
    "aspect_ratio": "9:16",
    "target_duration_sec": 10,
    "style": "cinematic animated drama",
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


def _project(client) -> dict:
    response = client.post("/api/projects", json=PROJECT)
    assert response.status_code == 201, response.text
    return response.json()


def _story(client, project, scenes=2) -> dict:
    job = _wait(
        client,
        client.post(
            f"/api/projects/{project['id']}/story/generate",
            json={"model": "mock", "scene_count": scenes},
        ).json()["job_id"],
    )
    assert job["status"] == "completed", job
    return client.get(f"/api/projects/{project['id']}/story").json()["document"]


def _clips(client, project, document) -> None:
    for scene in document["scenes"]:
        for kind in ("image", "video"):
            job = _wait(
                client,
                client.post(
                    f"/api/projects/{project['id']}/scenes/{scene['id']}/{kind}",
                    json={"provider": "mock"},
                ).json()["job_id"],
            )
            assert job["status"] == "completed", job
            approved = client.post(
                f"/api/projects/{project['id']}/media/{job['result']['asset_id']}/approve"
            )
            assert approved.status_code == 200, approved.text


def test_music_and_sfx_providers_are_reported(client):
    response = client.get("/api/providers").json()
    # The synth is a real local engine; `mock` was its old id.
    assert [p["id"] for p in response["music_providers"]] == ["pad-synth"]
    assert response["music_providers"][0]["available"] is True
    assert [p["id"] for p in response["sfx_providers"]] == ["pad-synth"]
    kinds = {item["id"] for item in response["sfx_kinds"]}
    assert kinds == {"ambience", "whoosh", "impact"}


def test_mock_music_is_audible_and_project_length(client, settings):
    project = _project(client)
    started = client.post(
        f"/api/projects/{project['id']}/music",
        json={"provider": "mock", "style": "warm hopeful strings"},
    )
    assert started.status_code == 202, started.text
    job = _wait(client, started.json()["job_id"])
    assert job["status"] == "completed", job
    assert job["result"]["max_db"] > -60

    tracks = client.get(f"/api/projects/{project['id']}/music").json()["tracks"]
    assert len(tracks) == 1
    track = tracks[0]
    assert track["asset_type"] == "music"
    assert track["status"] == "ready"
    assert track["settings"]["style"] == "warm hopeful strings"
    assert 9 <= track["duration_sec"] <= 11

    path = settings.projects_dir / project["dir_name"] / track["file_path"]
    assert path.is_file() and path.suffix == ".wav"
    assert ffmpeg_service.audio_levels(path)["max_db"] > -60


def test_mock_sfx_is_short_and_audible(client, settings):
    project = _project(client)
    document = _story(client, project)
    scene = document["scenes"][0]
    started = client.post(
        f"/api/projects/{project['id']}/scenes/{scene['id']}/sfx",
        json={"provider": "mock", "kind": "whoosh"},
    )
    job = _wait(client, started.json()["job_id"])
    assert job["status"] == "completed", job
    assets = client.get(
        f"/api/projects/{project['id']}/scenes/{scene['id']}/sfx"
    ).json()["assets"]
    assert len(assets) == 1
    asset = assets[0]
    assert asset["settings"]["kind"] == "whoosh"
    assert 0.5 <= asset["duration_sec"] <= 2.0
    path = settings.projects_dir / project["dir_name"] / asset["file_path"]
    assert ffmpeg_service.audio_levels(path)["max_db"] > -60


def test_unknown_sfx_kind_falls_back_to_ambience(client):
    project = _project(client)
    document = _story(client, project)
    scene = document["scenes"][0]
    job = _wait(
        client,
        client.post(
            f"/api/projects/{project['id']}/scenes/{scene['id']}/sfx",
            json={"provider": "mock", "kind": "explosion-of-colour"},
        ).json()["job_id"],
    )
    assert job["status"] == "completed", job
    assert job["result"]["duration_sec"] > 1.5  # ambience is the longest mock


def test_music_upload_validation(client, settings, tmp_path):
    project = _project(client)
    bad = client.post(
        f"/api/projects/{project['id']}/music/upload?filename=notes.txt",
        content=b"hello",
        headers={"content-type": "text/plain"},
    )
    assert bad.status_code == 415

    wav = tmp_path / "bed.wav"
    ffmpeg_service.run(
        [
            "-y",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=330:duration=2",
            str(wav),
        ]
    )
    ok = client.post(
        f"/api/projects/{project['id']}/music/upload?filename=bed.wav",
        content=wav.read_bytes(),
        headers={"content-type": "audio/wav"},
    )
    assert ok.status_code == 200, ok.text
    assert ok.json()["status"] == "approved"
    assert ok.json()["provider"] == "upload"


@pytest.mark.slow
def test_render_mixes_music_and_sfx_and_cleans_up(client, settings):
    project = _project(client)
    document = _story(client, project)
    _clips(client, project, document)

    music = _wait(
        client,
        client.post(
            f"/api/projects/{project['id']}/music", json={"provider": "mock"}
        ).json()["job_id"],
    )
    assert music["status"] == "completed", music
    assert (
        client.post(f"/api/projects/{project['id']}/media/{music['result']['asset_id']}/approve")
        .json()["status"]
        == "approved"
    )

    sfx_scene = document["scenes"][0]
    sfx = _wait(
        client,
        client.post(
            f"/api/projects/{project['id']}/scenes/{sfx_scene['id']}/sfx",
            json={"provider": "mock", "kind": "impact"},
        ).json()["job_id"],
    )
    assert sfx["status"] == "completed", sfx
    assert (
        client.post(f"/api/projects/{project['id']}/media/{sfx['result']['asset_id']}/approve")
        .json()["status"]
        == "approved"
    )

    render = _wait(
        client,
        client.post(f"/api/projects/{project['id']}/render").json()["job_id"],
        timeout=300,
    )
    assert render["status"] == "completed", render
    result = render["result"]
    assert result["music"] is True
    assert result["sfx_scenes"] == 1
    assert result["max_db"] > -60

    path = settings.projects_dir / project["dir_name"] / result["file_path"]
    levels = ffmpeg_service.audio_levels(path)
    assert levels["max_db"] > -30  # a real bed plus narration, not near-silence
    info = ffmpeg_service.probe(path)
    assert info["video_codec"] == "h264"
    assert info["audio_codec"] == "aac"
    assert info["subtitle_codec"] == "mov_text"

    # The scratch folder is gone after a successful export.
    assert not (settings.projects_dir / project["dir_name"] / "exports" / "work").exists()


@pytest.mark.slow
def test_unscored_export_gets_an_automatic_music_bed(client):
    """Nobody approved a track, so the render makes one instead of shipping silence."""
    project = _project(client)
    document = _story(client, project)
    _clips(client, project, document)
    for scene in document["scenes"]:
        _wait(
            client,
            client.post(
                f"/api/projects/{project['id']}/scenes/{scene['id']}/voice",
                json={"provider": "mock"},
            ).json()["job_id"],
        )
        narration = client.get(
            f"/api/projects/{project['id']}/media?scene_id={scene['id']}&asset_type=narration"
        ).json()["assets"][0]
        client.post(f"/api/projects/{project['id']}/media/{narration['id']}/approve")

    render = _wait(client, client.post(f"/api/projects/{project['id']}/render").json()["job_id"])
    assert render["status"] == "completed", render
    assert render["result"]["music"] is True
    assert render["result"]["music_auto"] is True
    assert render["result"]["sfx_scenes"] == 0
    # Mock narration is silent, so only the automatic bed can be audible here.
    assert render["result"]["max_db"] > -60
    tracks = client.get(f"/api/projects/{project['id']}/music").json()["tracks"]
    assert any(track["settings"].get("auto") for track in tracks)


def _band_mean_db(path, start: float, length: float, chain: str = "highpass=f=80,lowpass=f=160"):
    """Mean level of a narrow band (the music sits at ~110 Hz in these tests)."""
    import shutil
    import subprocess

    result = subprocess.run(
        [
            shutil.which("ffmpeg"),
            "-hide_banner",
            "-nostdin",
            "-ss",
            f"{start:.2f}",
            "-t",
            f"{length:.2f}",
            "-i",
            str(path),
            "-af",
            f"{chain},volumedetect",
            "-f",
            "null",
            "-",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    for line in result.stderr.splitlines():
        if "mean_volume:" in line:
            return float(line.split("mean_volume:")[1].split("dB")[0].strip())
    raise AssertionError(f"no mean_volume from ffmpeg:\n{result.stderr[-500:]}")


def test_music_ducks_under_a_sounding_foreground(tmp_path):

    from app.services.assembly_service import _mix_music

    joined = tmp_path / "joined.mp4"
    ffmpeg_service.run(
        [
            "-y",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=c=black:s=320x240:d=6",
            "-f",
            "lavfi",
            "-i",
            "aevalsrc=if(lt(t\\,2)\\,0.15*sin(2*PI*6000*t)\\,0):s=48000:d=6",
            "-map",
            "0:v",
            "-map",
            "1:a",
            "-t",
            "6",
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-ar",
            "48000",
            str(joined),
        ]
    )
    music = tmp_path / "bed.wav"
    ffmpeg_service.run(
        [
            "-y",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "aevalsrc=0.09*sin(2*PI*110*t):s=48000:d=6",
            "-c:a",
            "pcm_s16le",
            str(music),
        ]
    )

    mixed = tmp_path / "mixed.mp4"
    _mix_music(joined, music, mixed, 6.0)

    under_voice = _band_mean_db(mixed, 0.6, 1.0)
    after_voice = _band_mean_db(mixed, 3.2, 1.5)
    # The key sits at 6 kHz so the 110 Hz measurement only sees the bed.
    assert after_voice > under_voice + 8, (
        f"music did not duck: {under_voice} dB under speech vs {after_voice} dB after it"
    )


@pytest.mark.slow
def test_render_subtitle_timings_survive_missing_clip_metadata(client, settings):
    import re

    from app.database import get_db

    project = _project(client)
    document = _story(client, project)
    _clips(client, project, document)

    # Simulate assets whose stored duration was never filled in: the render must use
    # the lengths it measures while building segments.
    with get_db(settings) as conn:
        conn.execute(
            "UPDATE media_assets SET duration_sec = NULL WHERE project_id = ? AND asset_type = 'scene_clip'",
            (project["id"],),
        )

    render = _wait(client, client.post(f"/api/projects/{project['id']}/render").json()["job_id"])
    assert render["status"] == "completed", render

    srt = settings.projects_dir / project["dir_name"] / render["result"]["file_path"].replace(
        ".mp4", ".srt"
    )
    assert srt.is_file()
    ends = re.findall(r"-->\s*(\d\d):(\d\d):(\d\d),(\d\d\d)", srt.read_text(encoding="utf-8"))
    assert ends, "no cues in the exported subtitles"
    seconds = [int(h) * 3600 + int(m) * 60 + int(s) + int(ms) / 1000 for h, m, s, ms in ends]
    assert all(value > 0 for value in seconds), f"a cue ends at zero: {seconds}"
    assert max(seconds) >= render["result"]["duration_sec"] - 1.0
