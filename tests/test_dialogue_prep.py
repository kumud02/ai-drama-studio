"""Speech preparation: normalization, chunking, chunk audio and pause settings."""

from __future__ import annotations

import time
import wave
from pathlib import Path

import pytest

from app.models.story import StoryDocument
from app.services import audio_join, dialogue_chunker, nepali_text, subtitle_service


def _project(client) -> dict:
    response = client.post(
        "/api/projects",
        json={
            "title": "Prep check",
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


def _wait(client, job_id: str, timeout: float = 60.0) -> dict:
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


def _fake_engine(monkeypatch, root: Path):
    calls: list[str] = []

    def fake_speak(settings, *, text, out_path, **kwargs):
        calls.append(text)
        _write_wav(Path(out_path), 0.5)
        return {"duration_sec": 0.5}

    from app.routers import audio as audio_router
    from app.services import voice_profile_service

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
    return calls


def test_normalize_removes_invisibles_and_tidies_spacing():
    dirty = "  “ए यार,\u200b  आज\u00a0के गर्ने?\"  \n\n"
    cleaned = nepali_text.normalize(dirty)
    assert "\u200b" not in cleaned
    assert '"ए यार, आज के गर्ने?"' in cleaned
    assert "  " not in cleaned


def test_numbers_and_english_tokens_are_suggested_not_applied():
    text = "टिकट 12% सस्तो भयो, OK?"
    found = nepali_text.find_replacements(text)
    kinds = [item["kind"] for item in found]
    assert "number" in kinds and "english" in kinds
    number = next(item for item in found if item["kind"] == "number")
    assert number["suggestion"] == "बाह्र प्रतिशत"
    assert "12" in text  # the source is never rewritten in place


def test_number_spelling_covers_common_ranges():
    assert nepali_text.number_to_nepali(0) == "शून्य"
    assert nepali_text.number_to_nepali(21) == "एक्काइस" or nepali_text.number_to_nepali(21) == "बीस एक"
    assert "सय" in nepali_text.number_to_nepali(250)
    assert "हजार" in nepali_text.number_to_nepali(1200)
    assert nepali_text.spoken_number("12.5").startswith("बाह्र दशमलव")


def test_dictionary_maps_only_approved_words(tmp_path):
    from app.config import Settings
    from app.models.project import Project

    project = Project(
        id="p",
        title="Prep",
        idea="",
        language="ne",
        aspect_ratio="9:16",
        target_duration_sec=10,
        style="",
        audience="",
        stage="DRAFT",
        archived=False,
        dir_name="prep",
        created_at="now",
        updated_at="now",
    )
    settings = Settings(data_dir=tmp_path / "data")
    nepali_text.save_dictionary(settings, project, {"KK": "केके"})
    prepared = nepali_text.prepare_for_speech(settings, project, "KK आयो।")
    assert prepared == "केके आयो।"


def test_chunker_splits_sentences_and_ids_are_stable():
    chunks = dialogue_chunker.chunk("पहिलो वाक्य। दोस्रो वाक्य? तेस्रो!", max_chars=180)
    assert [chunk["id"] for chunk in chunks] == ["c1", "c2", "c3"]
    assert chunks[-1]["pause"] == "line"
    assert chunks[0]["pause"] == "sentence"

    long_text = "एक " * 200 + "।"
    long_chunks = dialogue_chunker.chunk(long_text, max_chars=80)
    assert all(len(chunk["text"]) <= 80 for chunk in long_chunks)
    assert len(long_chunks) > 1


def test_join_wavs_inserts_exact_silence(tmp_path):
    first = tmp_path / "a.wav"
    second = tmp_path / "b.wav"
    _write_wav(first, 0.5)
    _write_wav(second, 0.5)
    out = tmp_path / "joined.wav"
    duration = audio_join.join_wavs([first, second], 300, out)
    assert duration == pytest.approx(1.3, abs=0.01)
    assert _duration(out) == pytest.approx(1.3, abs=0.01)


def test_join_wavs_rejects_mismatched_formats(tmp_path):
    first = tmp_path / "a.wav"
    second = tmp_path / "b.wav"
    _write_wav(first, 0.2, rate=24000)
    _write_wav(second, 0.2, rate=48000)
    with pytest.raises(audio_join.AudioJoinError):
        audio_join.join_wavs([first, second], 200, tmp_path / "out.wav")


def test_prepare_previews_chunks_and_pronunciation(client, settings):
    project = _project(client)
    document = _story(client, project)
    scene = document["scenes"][0]
    client.put(
        f"/api/projects/{project['id']}/dialogue/pronunciation",
        json={"mapping": {"KK": "केके"}},
    )
    response = client.post(
        f"/api/projects/{project['id']}/dialogue/prepare",
        json={
            "scene_id": scene["id"],
            "line_index": 0,
            "text": "KK, 12% मात्र। अर्को वाक्य।",
        },
    )
    assert response.status_code == 200, response.text
    prepared = response.json()
    assert prepared["prepared"].startswith("केके")
    assert any(item["kind"] == "number" for item in prepared["replacements"])
    assert len(prepared["chunks"]) == 2
    assert prepared["chunks"][0]["id"] == "c1"


def test_chunked_synthesis_caches_chunks_and_serves_previews(client, settings, monkeypatch, tmp_path):
    from app.database import get_db
    from app.routers import audio as audio_router

    project = _project(client)
    document = _story(client, project)
    scene = document["scenes"][0]
    long_text = "ए यार, आज बिहानै उठेर धेरै टाढा हिँड्नुपर्‍यो। " * 4
    client.post(
        f"/api/projects/{project['id']}/dialogue/accept",
        json={"scene_id": scene["id"], "line_index": 0, "text": long_text},
    )
    calls = _fake_engine(monkeypatch, tmp_path)
    monkeypatch.setattr(
        audio_router, "_fit_scene_offsets", lambda *args, **kwargs: {}
    )
    monkeypatch.setattr(
        audio_router.assembly_service, "scene_durations", lambda *args, **kwargs: {scene["id"]: 20.0}
    )

    response = client.post(
        f"/api/projects/{project['id']}/scenes/{scene['id']}/lines",
        json={"indexes": [0]},
    )
    job = _wait(client, response.json()["job_id"])
    assert job["status"] == "completed", job
    assert len(calls) >= 3  # the long accepted line was split

    with get_db(settings) as conn:
        asset = conn.execute(
            "SELECT * FROM media_assets WHERE project_id = ? AND asset_type = 'voice_line' "
            "ORDER BY created_at DESC LIMIT 1",
            (project["id"],),
        ).fetchone()
    import json as jsonlib

    stored = jsonlib.loads(asset["settings"])
    chunks = stored["chunks"]
    assert len(chunks) == len(calls)
    assert stored["chunk_pause_ms"] == 220
    assert (stored["cache_key"] and stored["text_hash"])

    for index in range(len(chunks)):
        audio = client.get(
            f"/api/projects/{project['id']}/dialogue/{scene['id']}/lines/0/chunks/{index}/audio"
        )
        assert audio.status_code == 200, audio.text
        assert audio.headers["content-type"].startswith("audio/")

    # A partial re-take speaks only the requested chunk; the others come from cache.
    before = len(calls)
    response = client.post(
        f"/api/projects/{project['id']}/scenes/{scene['id']}/lines",
        json={"indexes": [0], "chunk_indexes": [1]},
    )
    job = _wait(client, response.json()["job_id"])
    assert job["status"] == "completed", job
    assert len(calls) == before + 1


def test_line_pause_setting_changes_timeline_gap(client, settings, monkeypatch, tmp_path):
    from app.database import get_db

    project = _project(client)
    document = _story(client, project)
    scene = document["scenes"][0]
    assert len(scene["dialogue"]) >= 2
    _fake_engine(monkeypatch, tmp_path)
    client.put(
        f"/api/projects/{project['id']}/dialogue/settings",
        json={"pause_line_ms": 800, "pause_chunk_ms": 150},
    )
    response = client.post(
        f"/api/projects/{project['id']}/scenes/{scene['id']}/lines",
        json={"indexes": [0, 1]},
    )
    job = _wait(client, response.json()["job_id"])
    assert job["status"] == "completed", job
    with get_db(settings) as conn:
        rows = conn.execute(
            "SELECT settings FROM media_assets WHERE project_id = ? AND asset_type = 'voice_line' "
            "ORDER BY created_at DESC LIMIT 2",
            (project["id"],),
        ).fetchall()
    import json as jsonlib

    offsets = sorted(
        float(jsonlib.loads(row["settings"]).get("offset") or 0.0) for row in rows
    )
    assert offsets[1] - offsets[0] == pytest.approx(1.3, abs=0.05)


def test_subtitles_use_accepted_spoken_text():
    document = StoryDocument.model_validate(
        {
            "title": "t",
            "language": "ne",
            "characters": [{"id": "character-1", "name": "सीता"}],
            "scenes": [
                {
                    "id": "scene-001",
                    "title": "s",
                    "characters": ["character-1"],
                    "dialogue": [
                        {"character_id": "character-1", "text": "पुरानो लाइन।"}
                    ],
                }
            ],
        }
    )
    scene = document.scenes[0]
    srt = subtitle_service.scene_srt(
        document, scene, 4.0, {0: (0.2, 2.0)}, accepted={0: "नयाँ बोली।"}
    )
    assert "नयाँ बोली।" in srt
    assert "पुरानो लाइन।" not in srt
