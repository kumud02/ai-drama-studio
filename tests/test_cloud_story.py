"""Cloud story providers: discovery, key handling, request shape and generation."""

from __future__ import annotations

import json
import time

import httpx
import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.services import cloud_llm_service, story_service

PROJECT = {
    "title": "The Long Road",
    "idea": "A student misses the last bus and meets a stranger who knew her father.",
    "language": "en",
    "aspect_ratio": "9:16",
    "target_duration_sec": 40,
    "style": "cinematic drama",
    "audience": "family",
}

STORY_JSON = json.dumps(
    {
        "title": "The Long Road",
        "language": "en",
        "logline": "A missed bus changes everything.",
        "synopsis": "Maya walks home and learns something about her father.",
        "characters": [
            {
                "id": "character-1",
                "name": "Maya",
                "role": "main character",
                "appearance": "student, short black hair",
                "clothing": "blue jacket",
                "personality": "stubborn",
            }
        ],
        "scenes": [
            {
                "id": "scene-001",
                "title": "Last Bus",
                "location": "bus stand",
                "time": "night",
                "characters": ["character-1"],
                "action": "The bus leaves without her.",
                "emotion": "frustration",
                "dialogue": [{"character_id": "character-1", "text": "Wait!"}],
                "narration": "",
                "visual_prompt": "Cinematic still, student at an empty bus stand at night",
            },
            {
                "id": "scene-002",
                "title": "The Stranger",
                "location": "village road",
                "time": "night",
                "characters": ["character-1"],
                "action": "She walks and meets an older man.",
                "emotion": "curiosity",
                "dialogue": [{"character_id": "character-1", "text": "You knew him?"}],
                "narration": "",
                "visual_prompt": "Cinematic still, two figures on a road at night",
            },
        ],
    }
)


def _project(client) -> dict:
    response = client.post("/api/projects", json=PROJECT)
    assert response.status_code == 201, response.text
    return response.json()


def _wait(client, job_id: str, timeout: float = 20.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        job = client.get(f"/api/jobs/{job_id}").json()
        if job["status"] in {"completed", "failed", "cancelled"}:
            return job
        time.sleep(0.05)
    raise AssertionError("job did not finish in time")


@pytest.fixture
def cloud_client(tmp_path):
    settings = Settings(
        data_dir=tmp_path / "cloud-data",
        ollama_base_url="http://127.0.0.1:9",
        ollama_timeout=1.0,
        health_timeout=0.3,
        openai_api_key="test-openai-key",
        gemini_api_key="test-gemini-key",
    )
    with TestClient(create_app(settings), base_url="http://127.0.0.1") as client:
        yield client


def test_story_providers_report_keys_and_pricing(client):
    providers = {p["id"]: p for p in client.get("/api/story/providers").json()["providers"]}
    assert set(providers) == {"ollama", "openai", "gemini", "mock"}
    assert providers["openai"]["available"] is False
    assert providers["openai"]["key_env"] == "OPENAI_API_KEY"
    assert "no free tier" in providers["openai"]["pricing"]
    assert providers["gemini"]["available"] is False
    assert providers["gemini"]["key_env"] == "GEMINI_API_KEY"
    assert "free tier" in providers["gemini"]["pricing"]
    assert providers["mock"]["available"] is True
    # Keys are never echoed.
    assert "test-" not in json.dumps(providers)


def test_cloud_providers_become_available_with_keys(cloud_client):
    providers = {p["id"]: p for p in cloud_client.get("/api/story/providers").json()["providers"]}
    assert providers["openai"]["available"] is True
    assert providers["gemini"]["available"] is True
    assert providers["openai"]["key_present"] is True
    assert "sk-" not in json.dumps(providers)


def test_generation_without_a_key_is_refused(client):
    project = _project(client)
    response = client.post(
        f"/api/projects/{project['id']}/story/generate",
        json={"provider": "gemini", "model": "gemini-2.0-flash"},
    )
    assert response.status_code == 409
    assert "GEMINI_API_KEY" in response.json()["detail"]


def test_unknown_provider_is_rejected(client):
    project = _project(client)
    response = client.post(
        f"/api/projects/{project['id']}/story/generate",
        json={"provider": "claude", "model": "x"},
    )
    assert response.status_code == 422


def test_openai_generation_saves_the_provider(cloud_client, monkeypatch):
    project = _project(cloud_client)
    calls = {}

    def fake_generate(settings, provider, model, prompt, temperature):
        calls.update(provider=provider, model=model, prompt=prompt)
        return STORY_JSON

    monkeypatch.setattr(cloud_llm_service, "generate", fake_generate)

    response = cloud_client.post(
        f"/api/projects/{project['id']}/story/generate",
        json={"provider": "openai", "model": "gpt-4o-mini", "scene_count": 2},
    )
    assert response.status_code == 202, response.text
    job = _wait(cloud_client, response.json()["job_id"])
    assert job["status"] == "completed", job
    assert job["result"]["provider"] == "openai"
    assert job["result"]["model"] == "gpt-4o-mini"
    assert calls["provider"] == "openai"
    assert "Story idea" in calls["prompt"]

    story = cloud_client.get(f"/api/projects/{project['id']}/story").json()
    assert story["version"]["provider"] == "openai"
    assert len(story["document"]["scenes"]) == 2


def test_gemini_job_records_gemini(cloud_client, monkeypatch):
    project = _project(cloud_client)
    monkeypatch.setattr(
        cloud_llm_service,
        "generate",
        lambda settings, provider, model, prompt, temperature: STORY_JSON,
    )
    response = cloud_client.post(
        f"/api/projects/{project['id']}/story/generate",
        json={"provider": "gemini", "model": "gemini-2.0-flash"},
    )
    job = _wait(cloud_client, response.json()["job_id"])
    assert job["status"] == "completed", job
    assert job["result"]["provider"] == "gemini"


def test_bad_json_gets_one_repair_attempt(cloud_client, monkeypatch):
    project = _project(cloud_client)
    answers = iter(["not json at all", STORY_JSON])

    def fake_generate(settings, provider, model, prompt, temperature):
        return next(answers)

    monkeypatch.setattr(cloud_llm_service, "generate", fake_generate)
    response = cloud_client.post(
        f"/api/projects/{project['id']}/story/generate",
        json={"provider": "openai", "model": "gpt-4o-mini"},
    )
    job = _wait(cloud_client, response.json()["job_id"])
    assert job["status"] == "completed", job


def test_cloud_failure_is_reported_on_the_job(cloud_client, monkeypatch):
    project = _project(cloud_client)

    def fail(settings, provider, model, prompt, temperature):
        raise cloud_llm_service.CloudLLMError("OpenAI rejected the API key (HTTP 401).")

    monkeypatch.setattr(cloud_llm_service, "generate", fail)
    response = cloud_client.post(
        f"/api/projects/{project['id']}/story/generate",
        json={"provider": "openai", "model": "gpt-4o-mini"},
    )
    job = _wait(cloud_client, response.json()["job_id"])
    assert job["status"] == "failed"
    assert "401" in job["error"]


# --------------------------------------------------------------------------- #
# Request shapes (no network)
# --------------------------------------------------------------------------- #

def test_openai_request_shape(monkeypatch, tmp_path):
    settings = Settings(data_dir=tmp_path, openai_api_key="sk-test")
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["auth"] = request.headers.get("authorization")
        seen["body"] = json.loads(request.content)
        return httpx.Response(
            200, json={"choices": [{"message": {"content": '{"ok": true}'}}]}
        )

    real_client = httpx.Client
    monkeypatch.setattr(
        cloud_llm_service.httpx,
        "Client",
        lambda **kwargs: real_client(transport=httpx.MockTransport(handler), **{
            key: value for key, value in kwargs.items() if key != "timeout"
        }),
    )
    text = cloud_llm_service.generate(settings, "openai", "gpt-4o-mini", "PROMPT", 0.7)
    assert text == '{"ok": true}'
    assert seen["url"].endswith("/chat/completions")
    assert seen["auth"] == "Bearer sk-test"
    assert seen["body"]["model"] == "gpt-4o-mini"
    assert seen["body"]["response_format"] == {"type": "json_object"}
    assert seen["body"]["messages"][-1]["content"] == "PROMPT"


def test_openai_key_never_appears_in_the_url(monkeypatch, tmp_path):
    settings = Settings(data_dir=tmp_path, openai_api_key="sk-secret")
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        return httpx.Response(200, json={"choices": [{"message": {"content": "{}"}}]})

    real_client = httpx.Client
    monkeypatch.setattr(
        cloud_llm_service.httpx,
        "Client",
        lambda **kwargs: real_client(
            transport=httpx.MockTransport(handler),
            **{key: value for key, value in kwargs.items() if key != "timeout"},
        ),
    )
    cloud_llm_service.generate(settings, "openai", "gpt-4o-mini", "p", 0.5)
    assert "sk-secret" not in seen["url"]


def test_gemini_request_shape(monkeypatch, tmp_path):
    settings = Settings(data_dir=tmp_path, gemini_api_key="g-test")
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["body"] = json.loads(request.content)
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {"content": {"parts": [{"text": '{"a": 1}'}]}}
                ]
            },
        )

    real_client = httpx.Client
    monkeypatch.setattr(
        cloud_llm_service.httpx,
        "Client",
        lambda **kwargs: real_client(
            transport=httpx.MockTransport(handler),
            **{key: value for key, value in kwargs.items() if key != "timeout"},
        ),
    )
    text = cloud_llm_service.generate(
        settings, "gemini", "gemini-2.0-flash", "PROMPT", 0.9
    )
    assert text == '{"a": 1}'
    assert ":generateContent" in seen["url"]
    assert "g-test" in seen["url"]
    body = seen["body"]
    assert body["contents"][0]["parts"][0]["text"] == "PROMPT"
    assert body["generationConfig"]["responseMimeType"] == "application/json"
    assert body["generationConfig"]["temperature"] == 0.9


def test_gemini_safety_block_is_an_error():
    with pytest.raises(cloud_llm_service.CloudLLMError, match="blocked"):
        cloud_llm_service.gemini_text({"promptFeedback": {"blockReason": "SAFETY"}})


def test_error_messages_are_actionable():
    assert "OPENAI_API_KEY" in str(cloud_llm_service._error(401, "", "openai"))
    assert "GEMINI_API_KEY" in str(cloud_llm_service._error(403, "", "gemini"))
    rate = str(cloud_llm_service._error(429, "", "gemini"))
    assert "free tier" in rate
    assert "model" in str(cloud_llm_service._error(404, "", "openai")).lower()


def test_provider_test_reports_missing_key(client):
    body = client.post(
        "/api/story/providers/test",
        json={"provider": "openai", "model": "gpt-4o-mini"},
    ).json()
    assert body["ok"] is False
    assert "OPENAI_API_KEY" in body["detail"]


def test_mock_story_still_works_through_the_provider_field(client):
    project = _project(client)
    response = client.post(
        f"/api/projects/{project['id']}/story/generate",
        json={"provider": "mock", "model": "mock"},
    )
    assert response.status_code == 202
    job = _wait(client, response.json()["job_id"])
    assert job["status"] == "completed"
    assert job["result"]["provider"] == "mock"


def test_story_prompt_is_shared_by_every_provider():
    project = type(
        "P",
        (),
        {
            "language": "en",
            "idea": "idea",
            "title": "title",
            "audience": "family",
            "style": "drama",
            "target_duration_sec": 50,
            "aspect_ratio": "9:16",
        },
    )()
    prompt = story_service.build_prompt(project, 3)
    assert "Exactly 3 scenes" in prompt
    assert "Return ONLY one JSON object" in prompt
