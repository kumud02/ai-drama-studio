"""Scene audio assembly: approved takes, pause profile, reuse."""

from __future__ import annotations

import time
import wave
from pathlib import Path

import pytest

from app.services import audio_assembly, ffmpeg_service, voice_profile_service

pytestmark = pytest.mark.skipif(
    ffmpeg_service.binary("ffmpeg") is None, reason="FFmpeg is not installed"
)


def _project(client) -> dict:
    response = client.post(
        "/api/projects",
        json={
            "title": "Scene audio check",
            "idea": "Two friends at a tea shop.",
            "language": "ne",
            "aspect_ratio": "9:16",
            "target_duration_sec": 20,
            "style": "cinematic animated drama",
            "audience": "",
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


def _wait(client, job_id: str, timeout: float = 120.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        job = client.get(f"/api/jobs/{job_id}").json()
        if job["status"] in {"completed", "failed", "cancelled"}:
            return job
        time.sleep(0.05)
    raise AssertionError("job did not finish")


def _story(client, project: dict) -> dict:
    response = client.post(
        f"/api/projects/{project['id']}/story/generate",
        json={"model": "mock", "scene_count": 2},
    )
    job = _wait(client, response.json()["job_id"])
    assert job["status"] == "completed", job
    return client.get(f"/api/projects/{project['id']}/story").json()["document"]


def _write_wav(path: Path, seconds: float = 0.5, rate: int = 24000) -> None:
    with wave.open(str(path), "wb") as sink:
        sink.setnchannels(1)
        sink.setsampwidth(2)
        sink.setframerate(rate)
        sink.writeframes(b"\x00\x00" * int(rate * seconds))


def _duration(path: Path) -> float:
    with wave.open(str(path), "rb") as source:
        return source.getnframes() / float(source.getframerate())


def _fake_engine(monkeypatch):
    from app.routers import audio as audio_router

    def fake_speak(settings, *, text, out_path, **kwargs):
        _write_wav(Path(out_path), 0.5)
        return {"duration_sec": 0.5}

    monkeypatch.setattr(
        audio_router.tts_service, "voicestudio_status", lambda settings: {"available": True}
    )
    monkeypatch.setattr(audio_router.tts_service, "speak", fake_speak)
    monkeypatch.setattr(
        voice_profile_service,
        "ensure_profile",
        lambda *args, **kwargs: {
            "voice_id": "v1",
            "voice_name": "Test voice",
            "emotion": "neutral",
            "speed": 1.0,
            "instruct": "",
        },
    )


def _lines(client, project: dict, scene_id: str):
    return client.post(
        f"/api/projects/{project['id']}/scenes/{scene_id}/lines",
        json={"indexes": [0, 1]},
    )


def test_assemble_scene_audio_places_takes_and_reuses(client, settings, monkeypatch):
    project = _project(client)
    document = _story(client, project)
    scene = document["scenes"][0]
    assert len(scene["dialogue"]) >= 2
    _fake_engine(monkeypatch)

    job = _wait(client, _lines(client, project, scene["id"]).json()["job_id"])
    assert job["status"] == "completed", job

    response = client.post(
        f"/api/projects/{project['id']}/scenes/{scene['id']}/audio/assemble"
    )
    assert response.status_code == 202, response.text
    job = _wait(client, response.json()["job_id"])
    assert job["status"] == "completed", job
    result = job["result"]
    assert result["reused"] is False
    assert result["duration_sec"] == pytest.approx(1.45, abs=0.08)
    file_response = client.get(result["url"])
    assert file_response.status_code == 200
    assert file_response.content[:4] == b"RIFF"

    current = client.get(
        f"/api/projects/{project['id']}/scenes/{scene['id']}/audio"
    ).json()
    assert current["asset_id"] == result["asset_id"]
    assert current["settings"]["line_count"] == 2
    assert current["settings"]["pause_ms"] == 300

    again = client.post(
        f"/api/projects/{project['id']}/scenes/{scene['id']}/audio/assemble"
    )
    job = _wait(client, again.json()["job_id"])
    assert job["status"] == "completed", job
    assert job["result"]["reused"] is True
    assert job["result"]["asset_id"] == result["asset_id"]


def test_pause_profile_changes_scene_audio(client, settings, monkeypatch):
    project = _project(client)
    document = _story(client, project)
    scene = document["scenes"][0]
    _fake_engine(monkeypatch)
    client.put(
        f"/api/projects/{project['id']}/dialogue/settings",
        json={"pause_line_ms": 900},
    )
    job = _wait(client, _lines(client, project, scene["id"]).json()["job_id"])
    assert job["status"] == "completed", job

    response = client.post(
        f"/api/projects/{project['id']}/scenes/{scene['id']}/audio/assemble"
    )
    job = _wait(client, response.json()["job_id"])
    assert job["status"] == "completed", job
    assert job["result"]["reused"] is False
    assert job["result"]["duration_sec"] == pytest.approx(2.05, abs=0.08)


def test_scene_audio_requires_approved_takes(client):
    project = _project(client)
    document = _story(client, project)
    scene = document["scenes"][0]
    response = client.post(
        f"/api/projects/{project['id']}/scenes/{scene['id']}/audio/assemble"
    )
    assert response.status_code == 409, response.text
    assert "approved" in response.json()["detail"]
    assert (
        client.get(f"/api/projects/{project['id']}/scenes/{scene['id']}/audio").status_code
        == 404
    )


def test_assemble_key_tracks_offsets_and_pause():
    entries = [
        {"asset_id": "a", "offset": 0.15, "trim_start": 0.0, "trim_end": 0.5},
        {"asset_id": "b", "offset": 0.95, "trim_start": 0.0, "trim_end": 0.5},
    ]
    first = audio_assembly.assemble_key(entries, 300)
    assert first == audio_assembly.assemble_key(list(entries), 300)
    assert first != audio_assembly.assemble_key(entries, 900)
    moved = [dict(entries[0]), dict(entries[1], offset=1.2)]
    assert first != audio_assembly.assemble_key(moved, 300)


def test_normalize_setting_rebuilds_and_is_recorded(client, settings, monkeypatch):
    project = _project(client)
    document = _story(client, project)
    scene = document["scenes"][0]
    _fake_engine(monkeypatch)
    job = _wait(client, _lines(client, project, scene["id"]).json()["job_id"])
    assert job["status"] == "completed", job

    first = client.post(
        f"/api/projects/{project['id']}/scenes/{scene['id']}/audio/assemble"
    )
    plain = _wait(client, first.json()["job_id"])
    assert plain["status"] == "completed", plain

    client.put(
        f"/api/projects/{project['id']}/dialogue/settings",
        json={"normalize_scene_audio": 1},
    )
    response = client.post(
        f"/api/projects/{project['id']}/scenes/{scene['id']}/audio/assemble"
    )
    normalized = _wait(client, response.json()["job_id"])
    assert normalized["status"] == "completed", normalized
    assert normalized["result"]["reused"] is False
    assert normalized["result"]["asset_id"] != plain["result"]["asset_id"]

    current = client.get(
        f"/api/projects/{project['id']}/scenes/{scene['id']}/audio"
    ).json()
    assert current["settings"]["normalize"] is True
    assert current["asset_id"] == normalized["result"]["asset_id"]

    again = client.post(
        f"/api/projects/{project['id']}/scenes/{scene['id']}/audio/assemble"
    )
    job = _wait(client, again.json()["job_id"])
    assert job["result"]["reused"] is True
