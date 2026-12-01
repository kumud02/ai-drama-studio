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


def _project(client, **overrides) -> dict:
    response = client.post("/api/projects", json={**PROJECT, **overrides})
    assert response.status_code == 201, response.text
    return response.json()


def _wait(client, job_id: str, timeout: float = 60.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        job = client.get(f"/api/jobs/{job_id}").json()
        if job["status"] in {"completed", "failed", "cancelled"}:
            return job
        time.sleep(0.05)
    raise AssertionError("job did not finish")


def _story(client, project, scenes=2) -> dict:
    response = client.post(
        f"/api/projects/{project['id']}/story/generate",
        json={"model": "mock", "scene_count": scenes},
    )
    job = _wait(client, response.json()["job_id"])
    assert job["status"] == "completed", job
    return client.get(f"/api/projects/{project['id']}/story").json()["document"]


def test_audio_providers_report_nepali_honestly(client):
    response = client.get("/api/providers")
    tts = {p["id"]: p for p in response.json()["tts_providers"]}
    assert tts["mock"]["available"] is True
    assert tts["macos-say"]["available"] is True
    # macOS ships no Nepali voice; the app must say so rather than pretend.
    assert tts.get("macos-say", {}).get("nepali_supported") is False
    assert tts["voicestudio"]["available"] in {True, False}


def test_saved_voice_studio_voices_can_be_listed_on_demand(client, monkeypatch):
    from app.services import tts_service

    project = _project(client)
    monkeypatch.setattr(
        tts_service,
        "voicestudio_status",
        lambda settings: {"available": True, "running": False},
    )
    monkeypatch.setattr(
        tts_service,
        "list_voices",
        lambda settings: [
            {"id": "f1527362", "name": "KK", "language": "nepali", "kind": "clone"}
        ],
    )

    response = client.get(f"/api/projects/{project['id']}/voices/saved")
    assert response.status_code == 200, response.text
    assert response.json()["voices"] == [
        {"id": "f1527362", "name": "KK", "language": "nepali", "kind": "clone"}
    ]


def test_mock_narration_generates_audio_with_timing(client, settings):
    project = _project(client)
    document = _story(client, project)
    scene = document["scenes"][0]

    response = client.post(
        f"/api/projects/{project['id']}/scenes/{scene['id']}/voice",
        json={"provider": "mock"},
    )
    assert response.status_code == 202, response.text
    job = _wait(client, response.json()["job_id"])
    assert job["status"] == "completed", job
    assert job["result"]["silent"] is True
    assert job["result"]["duration_sec"] > 0

    assets = client.get(
        f"/api/projects/{project['id']}/media?scene_id={scene['id']}&asset_type=narration"
    ).json()["assets"]
    assert len(assets) == 1
    asset = assets[0]
    path = settings.projects_dir / project["dir_name"] / asset["file_path"]
    assert path.is_file() and path.suffix == ".wav"
    info = ffmpeg_service.probe(path)
    assert info["has_audio"] is True
    assert info["duration_sec"] and info["duration_sec"] > 0
    assert asset["prompt"]  # the spoken text is recorded with the asset


def test_long_narration_is_fitted_instead_of_cut(tmp_path):
    from app.services.tts_service import TTSUnavailable, fit_to_scene

    take = tmp_path / "take.wav"
    ffmpeg_service.run(
        [
            "-y",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=220:duration=6",
            "-ar",
            "48000",
            "-c:a",
            "pcm_s16le",
            str(take),
        ]
    )

    fitted = fit_to_scene(take, 5.0)
    # Every word is kept: the take is sped up into the clip, not trimmed.
    assert fitted["fit_speed"] > 1.0
    assert 4.0 <= fitted["duration_sec"] <= 5.05

    # A take that would need heavy distortion is refused with a reason.
    with pytest.raises(TTSUnavailable, match="distorts"):
        fit_to_scene(take, 1.0)


def test_macos_say_refuses_nepali_with_a_clear_message(client):
    project = _project(client, language="ne")
    document = _story(client, project)
    scene = document["scenes"][0]
    response = client.post(
        f"/api/projects/{project['id']}/scenes/{scene['id']}/voice",
        json={"provider": "macos-say"},
    )
    job = _wait(client, response.json()["job_id"])
    assert job["status"] == "failed"
    assert "Nepali" in job["error"]


def test_subtitles_generate_edit_and_validate(client):
    project = _project(client)
    document = _story(client, project)
    scene = document["scenes"][0]

    generated = client.post(f"/api/projects/{project['id']}/scenes/{scene['id']}/subtitles")
    assert generated.status_code == 200, generated.text
    body = generated.json()
    assert "-->" in body["text"]
    assert body["asset"]["asset_type"] == "subtitle"
    assert body["asset"]["status"] == "approved"

    edited = client.put(
        f"/api/projects/{project['id']}/scenes/{scene['id']}/subtitles",
        json={"text": "1\n00:00:00,000 --> 00:00:03,000\nHand-edited line\n"},
    )
    assert edited.status_code == 200, edited.text
    assert "Hand-edited line" in edited.json()["text"]
    assert edited.json()["asset"]["provider"] == "user"

    current = client.get(f"/api/projects/{project['id']}/scenes/{scene['id']}/subtitles").json()
    assert "Hand-edited line" in current["text"]

    broken = client.put(
        f"/api/projects/{project['id']}/scenes/{scene['id']}/subtitles",
        json={"text": "no timing here"},
    )
    assert broken.status_code == 422


def test_stage_reaches_audio_ready(client):
    project = _project(client)
    document = _story(client, project, scenes=2)
    for scene in document["scenes"]:
        response = client.post(
            f"/api/projects/{project['id']}/scenes/{scene['id']}/subtitles"
        )
        assert response.status_code == 200
    assert client.get(f"/api/projects/{project['id']}").json()["stage"] == "AUDIO_READY"


def test_audio_upload_validation(client, settings, tmp_path):
    project = _project(client)
    document = _story(client, project)
    scene = document["scenes"][0]

    wav = tmp_path / "take.wav"
    ffmpeg_service.run(
        [
            "-y",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=2",
            "-ar",
            "48000",
            "-ac",
            "2",
            str(wav),
        ]
    )
    uploaded = client.post(
        f"/api/projects/{project['id']}/scenes/{scene['id']}/voice/upload?filename=take.wav",
        content=wav.read_bytes(),
        headers={"content-type": "audio/wav"},
    )
    assert uploaded.status_code == 200, uploaded.text
    asset = uploaded.json()
    assert asset["provider"] == "upload"
    assert asset["status"] == "approved"
    assert (settings.projects_dir / project["dir_name"] / asset["file_path"]).is_file()

    bad = client.post(
        f"/api/projects/{project['id']}/scenes/{scene['id']}/voice/upload?filename=notes.txt",
        content=b"hello",
        headers={"content-type": "text/plain"},
    )
    assert bad.status_code == 415

    fake = client.post(
        f"/api/projects/{project['id']}/scenes/{scene['id']}/voice/upload?filename=fake.wav",
        content=b"not audio at all",
        headers={"content-type": "audio/wav"},
    )
    assert fake.status_code == 415


def test_project_subtitles_combines_scene_edits(client):
    project = _project(client)
    document = _story(client, project, scenes=2)
    first = document["scenes"][0]
    client.put(
        f"/api/projects/{project['id']}/scenes/{first['id']}/subtitles",
        json={"text": "1\n00:00:00,000 --> 00:00:02,000\nCustom cue\n"},
    )
    combined = client.get(f"/api/projects/{project['id']}/subtitles.srt").json()
    assert "Custom cue" in combined["srt"]
    assert combined["srt"].count("-->") >= 2


def test_providers_state_what_the_engine_can_really_do(client):
    project = _project(client)
    _story(client, project, scenes=1)
    payload = client.get(f"/api/projects/{project['id']}/voices").json()
    caps = payload["provider"]["capabilities"]
    # VoiceStudio acts through speed, presets/tags and voice design — never a
    # free style prompt (its `--instruct` rejects style words).
    if payload["provider"]["available"]:
        assert caps["speed"] is True
        assert caps["emotion"] is True
        assert caps["emotion_tags"] is True
        assert caps["style_prompt"] is False

    providers = {p["id"]: p for p in client.get("/api/providers").json()["tts_providers"]}
    assert providers["mock"]["capabilities"]["emotion"] is False
    assert providers["mock"]["capabilities"]["speed"] is False
    assert "capabilities" in providers["macos-say"]
