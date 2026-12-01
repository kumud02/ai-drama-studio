import json
import time

from app.services import story_service

import pytest

from app.services.story_service import (
    normalize,
    parse_story,
    scene_count,
)
from app.models.story import Scene, StoryCharacter, StoryDocument

PROJECT = {
    "title": "गाउँको चिठ्ठी",
    "idea": "A young woman finds an old letter that changes how she sees her mother.",
    "language": "ne",
    "aspect_ratio": "9:16",
    "target_duration_sec": 60,
    "style": "cinematic animated drama",
    "audience": "family",
}


def _project(client) -> dict:
    response = client.post("/api/projects", json=PROJECT)
    assert response.status_code == 201, response.text
    return response.json()


def _wait_for_job(client, job_id: str, timeout: float = 15.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        job = client.get(f"/api/jobs/{job_id}").json()
        if job["status"] in {"completed", "failed", "cancelled"}:
            return job
        time.sleep(0.05)
    raise AssertionError(f"job {job_id} did not finish in time")


def _generate(client, project, model="mock") -> dict:
    response = client.post(
        f"/api/projects/{project['id']}/story/generate", json={"model": model}
    )
    assert response.status_code == 202, response.text
    return _wait_for_job(client, response.json()["job_id"])


def test_generate_story_with_mock_provider(client, settings):
    project = _project(client)
    job = _generate(client, project)
    assert job["status"] == "completed", job
    assert job["result"]["scene_count"] >= 4
    assert job["result"]["provider"] == "mock"

    story = client.get(f"/api/projects/{project['id']}/story").json()
    assert story["version"]["version"] == 1
    document = story["document"]
    assert document["language"] == "ne"
    assert document["title"] == "गाउँको चिठ्ठी"
    assert len(document["scenes"]) == job["result"]["scene_count"]
    assert document["scenes"][0]["dialogue"][0]["text"]
    assert document["scenes"][0]["visual_prompt"]

    # Files on disk, and the project moved forward one stage.
    story_dir = settings.projects_dir / project["dir_name"] / "story"
    assert (story_dir / "story.md").is_file()
    assert (story_dir / "scenes.json").is_file()
    scenes_on_disk = json.loads((story_dir / "scenes.json").read_text(encoding="utf-8"))
    assert len(scenes_on_disk) == len(document["scenes"])
    assert client.get(f"/api/projects/{project['id']}").json()["stage"] == "STORY_READY"


def test_edit_saves_a_new_version_without_touching_the_old_one(client):
    project = _project(client)
    _generate(client, project)
    before = client.get(f"/api/projects/{project['id']}/story").json()

    edited = dict(before["document"])
    edited["title"] = "मेरो नयाँ शीर्षक"
    edited["scenes"] = before["document"]["scenes"][:3]
    response = client.put(
        f"/api/projects/{project['id']}/story",
        json={"document": edited, "note": "shortened by hand"},
    )
    assert response.status_code == 200, response.text
    saved = response.json()
    assert saved["version"]["version"] == 2
    assert saved["version"]["status"] == "edited"
    assert saved["document"]["title"] == "मेरो नयाँ शीर्षक"
    assert len(saved["document"]["scenes"]) == 3

    versions = client.get(f"/api/projects/{project['id']}/story/versions").json()
    assert [v["version"] for v in versions] == [2, 1]
    assert versions[1]["status"] == "generated"


def test_story_is_empty_before_generating(client):
    project = _project(client)
    body = client.get(f"/api/projects/{project['id']}/story").json()
    assert body["version"] is None
    assert body["document"] is None


def test_invalid_story_payload_is_rejected(client):
    project = _project(client)
    response = client.put(
        f"/api/projects/{project['id']}/story",
        json={"document": {"title": "x", "scenes": "not-a-list"}},
    )
    assert response.status_code == 422


def test_generation_fails_clearly_when_ollama_is_offline(client):
    project = _project(client)
    job = _generate(client, project, model="gemma3:4b")
    assert job["status"] == "failed"
    assert "Cannot reach Ollama" in job["error"]


def test_unknown_project_is_404(client):
    response = client.post(
        "/api/projects/00000000-0000-4000-8000-000000000000/story/generate",
        json={"model": "mock"},
    )
    assert response.status_code == 404


def test_cancel_is_a_no_op_for_finished_jobs(client):
    project = _project(client)
    job = _generate(client, project)
    response = client.post(f"/api/jobs/{job['id']}/cancel")
    assert response.status_code == 200
    assert response.json()["status"] == "completed"


def test_scene_count_scales_with_duration():
    # One ~5 s scene per beat, so a one-minute film is twelve scenes and the
    # local clip engine never has to stretch a take into slow motion.
    assert scene_count(30) == 6
    assert scene_count(60) == 12
    assert scene_count(90) == 16


def test_parse_story_accepts_fenced_json_and_links_characters_by_name():
    raw = """Here is the story:
```json
{
  "title": "परीक्षा",
  "characters": [{"name": "राम", "role": "मुख्य"}],
  "scenes": [
    {
      "title": "सुरुवात",
      "characters": ["राम"],
      "dialogue": [{"character_id": "राम", "text": "नमस्ते"}],
      "visual_prompt": "a boy waving"
    }
  ]
}
```"""
    document = parse_story(raw, "ne")
    assert document.characters[0].id == "character-1"
    assert document.scenes[0].characters == ["character-1"]
    assert document.scenes[0].dialogue[0].character_id == "character-1"
    assert document.scenes[0].visual_prompt == "a boy waving"


def test_normalize_makes_ids_unique():
    document = StoryDocument(
        title="t",
        characters=[
            StoryCharacter(id="character-1", name="A"),
            StoryCharacter(id="character-1", name="B"),
        ],
        scenes=[Scene(id="scene-001", characters=["character-1", "character-1"])],
    )
    normalized = normalize(document)
    assert [c.id for c in normalized.characters] == ["character-1", "character-1-2"]
    assert normalized.scenes[0].characters == ["character-1"]


def test_parse_story_rejects_garbage():
    with pytest.raises(ValueError):
        parse_story("I could not write a story today.", "ne")


class _PromptProject:
    def __init__(self, language: str):
        self.language = language
        self.idea = "A boy finds a brass key in an old radio."
        self.title = "Smoke"
        self.audience = "family"
        self.style = "cinematic storybook drama"
        self.target_duration_sec = 30
        self.aspect_ratio = "9:16"


def test_english_prompt_uses_an_english_schema_example():
    prompt = story_service.build_prompt(_PromptProject("en"), 3)
    assert '"language": "en"' in prompt
    assert '"language": "ne"' not in prompt
    # No Devanagari anywhere: a Nepali example made English projects answer in Nepali.
    assert not any("\u0900" <= char <= "\u097f" for char in prompt)
    assert "placeholders that must be replaced" in prompt


def test_nepali_prompt_keeps_a_devanagari_schema_example():
    prompt = story_service.build_prompt(_PromptProject("ne"), 3)
    assert '"language": "ne"' in prompt
    assert any("\u0900" <= char <= "\u097f" for char in prompt)
    assert "Nepali" in prompt


def test_hindi_prompt_uses_a_hindi_schema_example():
    prompt = story_service.build_prompt(_PromptProject("hi"), 3)
    assert '"language": "hi"' in prompt
    assert any("\u0900" <= char <= "\u097f" for char in prompt)
