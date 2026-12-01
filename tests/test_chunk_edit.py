"""Audio-only chunk edits: apply, go stale, and leave other chunks cached."""

from __future__ import annotations

import time
import wave
from pathlib import Path

import pytest

from app.services import ffmpeg_service, voice_profile_service

pytestmark = pytest.mark.skipif(
    ffmpeg_service.binary("ffmpeg") is None, reason="FFmpeg is not installed"
)

LONG_LINE = (
    "आमा, आज बिहानैदेखि हावा एकदम चिसो छ र बस पनि धेरै ढिलो आयो। "
    "त्यसैले मैले छाता लिएर हिँड्ने निर्णय गरेँ, तर बाटोमा पानी परिरहेको थियो।"
)
EDITED = "नमस्ते, यो बदलिएको पहिलो खण्ड हो।"


def _project(client) -> dict:
    response = client.post(
        "/api/projects",
        json={
            "title": "Chunk edit check",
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
        json={"model": "mock", "scene_count": 1},
    )
    job = _wait(client, response.json()["job_id"])
    assert job["status"] == "completed", job
    return client.get(f"/api/projects/{project['id']}/story").json()["document"]


def _write_wav(path: Path, seconds: float = 0.4, rate: int = 24000) -> None:
    with wave.open(str(path), "wb") as sink:
        sink.setnchannels(1)
        sink.setsampwidth(2)
        sink.setframerate(rate)
        sink.writeframes(b"\x00\x00" * int(rate * seconds))


def _fake_engine(monkeypatch) -> list[str]:
    from app.routers import audio as audio_router

    spoken: list[str] = []

    def fake_speak(settings, *, text, out_path, **kwargs):
        spoken.append(text)
        _write_wav(Path(out_path))
        return {"duration_sec": 0.4}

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
    return spoken


def _prepare(client, project: dict, scene_id: str, index: int = 0) -> dict:
    response = client.post(
        f"/api/projects/{project['id']}/dialogue/prepare",
        json={"scene_id": scene_id, "line_index": index},
    )
    assert response.status_code == 200, response.text
    return response.json()


def test_chunk_text_edit_is_audio_only_and_keeps_other_chunks(client, settings, monkeypatch):
    project = _project(client)
    document = _story(client, project)
    scene = document["scenes"][0]
    spoken = _fake_engine(monkeypatch)

    accepted = client.post(
        f"/api/projects/{project['id']}/dialogue/accept",
        json={"scene_id": scene["id"], "line_index": 0, "text": LONG_LINE},
    )
    assert accepted.status_code == 200, accepted.text
    client.put(
        f"/api/projects/{project['id']}/dialogue/settings",
        json={"chunk_chars": 60, "pause_chunk_ms": 100},
    )

    prepared = _prepare(client, project, scene["id"])
    assert prepared["source"].strip() == LONG_LINE.strip()
    chunks = prepared["chunks"]
    assert len(chunks) >= 3, chunks
    original_first = chunks[0]["text"]

    saved = client.put(
        f"/api/projects/{project['id']}/dialogue/{scene['id']}/lines/0/chunks/0",
        json={"text": EDITED, "base_text": original_first},
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["chunk"]["text"] == EDITED
    assert saved.json()["chunks"][0]["edited"] is True
    assert saved.json()["chunks"][0]["base_text"] == original_first
    assert saved.json()["chunks"][1]["text"] == chunks[1]["text"]

    # A save made for a chunk that no longer exists is refused.
    stale = client.put(
        f"/api/projects/{project['id']}/dialogue/{scene['id']}/lines/0/chunks/0",
        json={"text": "अर्को", "base_text": "पुरानो खण्ड"},
    )
    assert stale.status_code == 409, stale.text

    job = _wait(
        client,
        client.post(
            f"/api/projects/{project['id']}/scenes/{scene['id']}/lines",
            json={"indexes": [0]},
        ).json()["job_id"],
    )
    assert job["status"] == "completed", job
    assert spoken[0] == EDITED
    assert chunks[1]["text"] in spoken
    assert original_first not in spoken

    # Re-taking only chunk 0 speaks only the edited chunk.
    spoken.clear()
    job = _wait(
        client,
        client.post(
            f"/api/projects/{project['id']}/scenes/{scene['id']}/lines",
            json={"indexes": [0], "chunk_indexes": [0]},
        ).json()["job_id"],
    )
    assert job["status"] == "completed", job
    assert spoken == [EDITED]

    board = client.get(f"/api/projects/{project['id']}/dialogue").json()
    line = next(
        item
        for item in board["lines"]
        if item["scene_id"] == scene["id"] and item["line_index"] == 0
    )
    manifest = line["chunks"]
    assert manifest[0]["text"] == EDITED
    assert manifest[0]["edited"] is True
    assert manifest[0]["base_text"] == original_first
    assert manifest[1]["text"] == chunks[1]["text"]
    assert manifest[1]["edited"] is False

    # Resetting restores the prepared chunk text; the approved line never moved.
    reset = client.delete(
        f"/api/projects/{project['id']}/dialogue/{scene['id']}/lines/0/chunks/0"
    )
    assert reset.status_code == 200, reset.text
    after = _prepare(client, project, scene["id"])
    assert after["chunks"][0]["text"] == original_first
    assert not after["chunks"][0].get("edited")
    assert after["source"].strip() == LONG_LINE.strip()


def test_chunk_override_is_ignored_once_the_line_changes(client, settings):
    from app.services import chunk_overrides

    project = _project(client)
    document = _story(client, project)
    scene = document["scenes"][0]
    client.post(
        f"/api/projects/{project['id']}/dialogue/accept",
        json={"scene_id": scene["id"], "line_index": 0, "text": LONG_LINE},
    )
    client.put(
        f"/api/projects/{project['id']}/dialogue/settings",
        json={"chunk_chars": 60},
    )
    chunks = _prepare(client, project, scene["id"])["chunks"]
    chunk_overrides.set_text(
        settings,
        project["id"],
        scene["id"],
        0,
        0,
        chunks[0]["text"],
        EDITED,
    )
    assert _prepare(client, project, scene["id"])["chunks"][0]["text"] == EDITED

    # The line's spoken text changed: the old chunk no longer exists, so the
    # saved edit must not appear or be spoken.
    client.post(
        f"/api/projects/{project['id']}/dialogue/accept",
        json={"scene_id": scene["id"], "line_index": 0, "text": "छोटो नयाँ वाक्य।"},
    )
    after = _prepare(client, project, scene["id"])
    assert len(after["chunks"]) == 1
    assert after["chunks"][0]["text"] == "छोटो नयाँ वाक्य।"
    assert not after["chunks"][0].get("edited")
