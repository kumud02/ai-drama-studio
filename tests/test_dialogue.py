"""Nepali naturalizer: drafts never touch the approved screenplay."""

from __future__ import annotations

import time

from app.routers import dialogue as dialogue_router
from app.services import dialogue_naturalizer, voice_profile_service


def _project(client) -> dict:
    response = client.post(
        "/api/projects",
        json={
            "title": "Beer at Night",
            "idea": "Two friends argue about coming home late.",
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


def _story(client, project: dict, scenes: int = 2) -> dict:
    response = client.post(
        f"/api/projects/{project['id']}/story/generate",
        json={"model": "mock", "scene_count": scenes},
    )
    assert response.status_code == 202, response.text
    job = _wait(client, response.json()["job_id"])
    assert job["status"] == "completed", job
    return client.get(f"/api/projects/{project['id']}/story").json()["document"]


def _online(monkeypatch):
    """Pretend Ollama has one completion model, so the routes can queue work."""
    monkeypatch.setattr(
        dialogue_router.ollama_service,
        "status",
        lambda settings: {
            "available": True,
            "detail": "",
            "model_details": [{"name": "test:4b", "capabilities": ["completion"]}],
        },
    )


def test_board_lists_every_line_with_its_original_text(client):
    project = _project(client)
    document = _story(client, project)
    response = client.get(f"/api/projects/{project['id']}/dialogue")
    assert response.status_code == 200, response.text
    board = response.json()
    expected = [
        (scene["id"], index, line["text"])
        for scene in document["scenes"]
        for index, line in enumerate(scene["dialogue"])
    ]
    assert [(line["scene_id"], line["line_index"], line["original"]) for line in board["lines"]] == expected
    assert all(line["status"] == "pending" for line in board["lines"])
    assert board["models"]["models"] == []  # nothing listens in tests


def test_naturalize_proposes_without_rewriting_the_story(client, monkeypatch):
    project = _project(client)
    document = _story(client, project)
    scene = document["scenes"][0]
    _online(monkeypatch)
    seen: dict = {}

    def fake_naturalize(settings, model, original, **context):
        seen.update({"model": model, "original": original, **context})
        return {
            "dialogue": "लुकास! फेरि ढिलो आएको?",
            "flags": [{"code": "too_formal", "message": "Sounds formal."}],
            "raw": "{}",
        }

    monkeypatch.setattr(dialogue_router.dialogue_naturalizer, "naturalize", fake_naturalize)

    response = client.post(
        f"/api/projects/{project['id']}/dialogue/naturalize",
        json={"scene_id": scene["id"], "indexes": [0]},
    )
    assert response.status_code == 202, response.text
    job = _wait(client, response.json()["job_id"])
    assert job["status"] == "completed", job
    assert seen["model"] == "test:4b"  # best installed when the story used mock
    assert seen["original"] == scene["dialogue"][0]["text"]

    board = client.get(f"/api/projects/{project['id']}/dialogue").json()
    line = next(item for item in board["lines"] if item["scene_id"] == scene["id"] and item["line_index"] == 0)
    assert line["status"] == "proposed"
    assert line["naturalized"] == "लुकास! फेरि ढिलो आएको?"
    assert line["flags"][0]["code"] == "too_formal"

    # The approved screenplay is untouched.
    story = client.get(f"/api/projects/{project['id']}/story").json()["document"]
    assert story["scenes"][0]["dialogue"][0]["text"] == scene["dialogue"][0]["text"]


def test_accept_stores_reviewed_text_and_reject_keeps_original(client, monkeypatch):
    project = _project(client)
    document = _story(client, project)
    scene = document["scenes"][0]
    _online(monkeypatch)

    response = client.post(
        f"/api/projects/{project['id']}/dialogue/accept",
        json={"scene_id": scene["id"], "line_index": 0, "text": "  “ए यार, के भयो?”  "},
    )
    assert response.status_code == 200, response.text
    line = response.json()["line"]
    assert line["status"] == "accepted"
    assert line["naturalized"] == "ए यार, के भयो?"

    response = client.post(
        f"/api/projects/{project['id']}/dialogue/reject",
        json={"scene_id": scene["id"], "line_index": 0},
    )
    assert response.status_code == 200, response.text
    assert response.json()["line"]["status"] == "rejected"

    story = client.get(f"/api/projects/{project['id']}/story").json()["document"]
    assert story["scenes"][0]["dialogue"][0]["text"] == scene["dialogue"][0]["text"]


def test_naturalize_reports_offline_ollama_without_touching_anything(client):
    project = _project(client)
    document = _story(client, project)
    response = client.post(
        f"/api/projects/{project['id']}/dialogue/naturalize",
        json={"scene_id": document["scenes"][0]["id"], "indexes": [0]},
    )
    assert response.status_code == 409, response.text
    assert "Ollama" in response.json()["detail"]
    board = client.get(f"/api/projects/{project['id']}/dialogue").json()
    assert all(line["status"] == "pending" for line in board["lines"])


def test_flags_are_ui_only_and_never_rewrite_text():
    flags = dialogue_naturalizer.assess(
        "कृपया, Luke, यो कुरा बुझ्नुहुन्छ?",
        "लुकास, यो कुरा बुझ",
        ["unclear"],
    )
    codes = [flag["code"] for flag in flags]
    assert codes == ["english", "too_formal", "unclear"]
    assert all(flag["message"] for flag in flags)
    assert flags[0]["code"] in dialogue_naturalizer.FLAG_MESSAGES


def test_prompt_holds_the_rules_and_the_original_line():
    prompt = dialogue_naturalizer.build_prompt(
        "लुकास, तिमी फेरि ढिलो आयौ।",
        scene="रात, घरको बैठक",
        speaker="सीता",
        personality="सीधा बोल्ने",
        emotion="रिस",
    )
    assert "Devanagari" in prompt
    assert "Do not add or remove story events" in prompt
    assert "ORIGINAL DIALOGUE:\nलुकास, तिमी फेरि ढिलो आयौ।" in prompt
    assert "रिस" in prompt


def test_plain_devanagari_answer_is_used_with_a_flag():
    parsed = dialogue_naturalizer.parse_output("बस्, त्यही सोच्दै थिएँ।")
    assert parsed["dialogue"] == "बस्, त्यही सोच्दै थिएँ।"
    assert parsed["flags"] == ["unstructured"]


def _save_document(client, project: dict, document: dict) -> None:
    response = client.put(
        f"/api/projects/{project['id']}/story",
        json={"document": document, "note": "test edit"},
    )
    assert response.status_code == 200, response.text


def _accept(client, project: dict, scene_id: str, index: int, text: str) -> dict:
    response = client.post(
        f"/api/projects/{project['id']}/dialogue/accept",
        json={"scene_id": scene_id, "line_index": index, "text": text},
    )
    assert response.status_code == 200, response.text
    return response.json()["line"]


def test_changed_line_clears_the_old_proposal(client):
    import copy

    project = _project(client)
    document = _story(client, project)
    scene = document["scenes"][0]
    accepted = _accept(client, project, scene["id"], 0, "ए यार, आज बस् न।")
    assert accepted["status"] == "accepted"

    edited = copy.deepcopy(document)
    edited["scenes"][0]["dialogue"][0]["text"] = "यो लाइन अहिले फेरियो।"
    _save_document(client, project, edited)

    board = client.get(f"/api/projects/{project['id']}/dialogue").json()
    line = next(
        item
        for item in board["lines"]
        if item["scene_id"] == scene["id"] and item["line_index"] == 0
    )
    assert line["original"] == "यो लाइन अहिले फेरियो।"
    assert line["status"] == "stale"
    assert line["naturalized"] == ""


def test_removed_line_deletes_its_draft(client):
    import copy

    project = _project(client)
    document = _story(client, project)
    scene = document["scenes"][0]
    _accept(client, project, scene["id"], 0, "पहिलो लाइन।")
    _accept(client, project, scene["id"], 1, "दोस्रो लाइन।")

    edited = copy.deepcopy(document)
    edited["scenes"][0]["dialogue"].pop(1)
    _save_document(client, project, edited)

    board = client.get(f"/api/projects/{project['id']}/dialogue").json()
    kept = [
        item
        for item in board["lines"]
        if item["scene_id"] == scene["id"]
    ]
    assert len(kept) == len(edited["scenes"][0]["dialogue"])
    assert [item["line_index"] for item in kept] == list(
        range(len(edited["scenes"][0]["dialogue"]))
    )


def test_accepted_text_is_voiced_and_stale_acceptance_is_ignored(client, settings, monkeypatch):
    import copy
    from pathlib import Path

    from app.database import get_db
    from app.routers import audio as audio_router

    project = _project(client)
    document = _story(client, project)
    scene = document["scenes"][0]
    original = scene["dialogue"][0]["text"]
    accepted = "ए यार, आज बस् न।"
    _accept(client, project, scene["id"], 0, accepted)

    spoken: list[str] = []

    def fake_speak(settings, *, text, out_path, **kwargs):
        spoken.append(text)
        Path(out_path).write_bytes(b"RIFF")
        return {"duration_sec": 1.2}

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
    monkeypatch.setattr(audio_router, "_fit_scene_offsets", lambda *args, **kwargs: {})

    response = client.post(
        f"/api/projects/{project['id']}/scenes/{scene['id']}/lines",
        json={"indexes": [0]},
    )
    job = _wait(client, response.json()["job_id"])
    assert job["status"] == "completed", job
    assert spoken == [accepted]

    with get_db(settings) as conn:
        asset = conn.execute(
            "SELECT prompt, settings FROM media_assets "
            "WHERE project_id = ? AND asset_type = 'voice_line' AND scene_id = ? "
            "ORDER BY created_at DESC LIMIT 1",
            (project["id"], scene["id"]),
        ).fetchone()
    assert asset["prompt"] == accepted
    stored = __import__("json").loads(asset["settings"])
    assert stored["naturalized"] is True
    assert stored["source_text"] == original

    # After the screenplay line changes, the old acceptance no longer applies.
    edited = copy.deepcopy(document)
    edited["scenes"][0]["dialogue"][0]["text"] = "यो नयाँ लाइन हो।"
    _save_document(client, project, edited)
    response = client.post(
        f"/api/projects/{project['id']}/scenes/{scene['id']}/lines",
        json={"indexes": [0]},
    )
    job = _wait(client, response.json()["job_id"])
    assert job["status"] == "completed", job
    assert spoken[-1] == "यो नयाँ लाइन हो।"
