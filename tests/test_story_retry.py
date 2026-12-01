import json

import httpx
import pytest

from app.models.project import Project
from app.services import story_service

PROJECT = Project(
    id="00000000-0000-4000-8000-000000000000",
    title="परीक्षा",
    idea="A letter changes a family.",
    language="ne",
    aspect_ratio="9:16",
    target_duration_sec=60,
    style="cinematic animated drama",
    audience="",
    stage="DRAFT",
    archived=False,
    dir_name="probe",
    created_at="",
    updated_at="",
)

VALID_STORY = {
    "title": "परीक्षा",
    "language": "ne",
    "logline": "एक चिठ्ठीले परिवार बदल्छ।",
    "characters": [{"id": "character-1", "name": "राम"}],
    "scenes": [
        {
            "id": "scene-001",
            "title": "सुरुवात",
            "characters": ["character-1"],
            "dialogue": [{"character_id": "character-1", "text": "नमस्ते"}],
            "visual_prompt": "a boy waving in a village",
        }
    ],
}


def test_repeat_abort_response_is_typed_and_clear():
    response = httpx.Response(
        500, json={"error": "prediction aborted, token repeat limit reached"}
    )
    error = story_service._response_error(response)
    assert isinstance(error, story_service.RepeatLoopError)
    assert "repeating" in str(error)

    other = story_service._response_error(httpx.Response(500, text="out of memory"))
    assert type(other) is story_service.StoryGenerationError
    assert "HTTP 500" in str(other)


def test_retry_uses_adjusted_sampling():
    first = story_service._sampling_options(0.8, 1)
    retry = story_service._sampling_options(0.8, 2)
    assert first == {"temperature": 0.8, "num_predict": 4096}
    assert retry["repeat_penalty"] > 1.0
    assert retry["repeat_last_n"] >= 1024
    assert retry["num_predict"] < 4096
    assert retry["temperature"] > first["temperature"]


def test_repeat_abort_retries_once_then_succeeds(monkeypatch, settings):
    attempts = []

    def fake_generate(settings_, model, prompt, temperature, attempt=1):
        attempts.append(attempt)
        if attempt == 1:
            raise story_service.RepeatLoopError("loop", raw="{}")
        return json.dumps(VALID_STORY, ensure_ascii=False)

    monkeypatch.setattr(story_service, "_ollama_generate", fake_generate)

    generated = story_service.generate_story(settings, PROJECT, "gemma4:12b")
    assert attempts == [1, 2]
    assert generated.model == "gemma4:12b"
    assert generated.provider == "ollama"
    assert generated.document.scenes[0].title == "सुरुवात"


def test_two_repeat_aborts_give_a_clear_error(monkeypatch, settings):
    def always_loops(settings_, model, prompt, temperature, attempt=1):
        raise story_service.RepeatLoopError("loop", raw="repeat limit reached")

    monkeypatch.setattr(story_service, "_ollama_generate", always_loops)

    with pytest.raises(story_service.StoryGenerationError) as caught:
        story_service.generate_story(settings, PROJECT, "gemma3:4b")

    message = str(caught.value)
    assert "repeating" in message
    assert "gemma4:12b" in message
    assert caught.value.raw == "repeat limit reached"


def test_connection_error_is_not_retried(monkeypatch, settings):
    calls = []

    def unreachable(settings_, model, prompt, temperature, attempt=1):
        calls.append(attempt)
        raise story_service.StoryGenerationError("Cannot reach Ollama")

    monkeypatch.setattr(story_service, "_ollama_generate", unreachable)

    with pytest.raises(story_service.StoryGenerationError):
        story_service.generate_story(settings, PROJECT, "gemma4:12b")
    assert calls == [1]
