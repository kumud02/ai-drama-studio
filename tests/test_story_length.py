import time

from app.models.project import Project
from app.services.story_service import build_prompt


def _project(language="en"):
    return Project(
        id="00000000-0000-4000-8000-000000000000",
        title="The Last Bus",
        idea="A student misses the last bus and walks home with a stranger.",
        language=language,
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


def test_prompt_uses_requested_scene_count():
    assert "Exactly 3 scenes" in build_prompt(_project(), 3)
    assert "Exactly 8 scenes" in build_prompt(_project(), 8)


def test_prompt_scene_count_follows_duration_by_default():
    assert "Exactly 12 scenes" in build_prompt(_project())


def test_prompt_is_language_aware():
    english = build_prompt(_project("en"), 3)
    assert "English short-drama screenwriter" in english
    assert "Nepali names" not in english

    nepali = build_prompt(_project("ne"), 3)
    assert "Nepali short-drama screenwriter" in nepali
    assert "Nepali names" in nepali


def test_api_rejects_impossible_scene_count(client):
    project = client.post(
        "/api/projects",
        json={"title": "Test", "idea": "x", "language": "en"},
    ).json()
    response = client.post(
        f"/api/projects/{project['id']}/story/generate",
        json={"model": "mock", "scene_count": 0},
    )
    assert response.status_code == 422


def test_mock_generation_respects_short_length(client):
    project = client.post(
        "/api/projects",
        json={"title": "Test", "idea": "x", "language": "en"},
    ).json()
    response = client.post(
        f"/api/projects/{project['id']}/story/generate",
        json={"model": "mock", "scene_count": 3},
    )
    job_id = response.json()["job_id"]
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        job = client.get(f"/api/jobs/{job_id}").json()
        if job["status"] in {"completed", "failed"}:
            break
        time.sleep(0.05)
    assert job["result"]["scene_count"] == 3
    story = client.get(f"/api/projects/{project['id']}/story").json()
    assert len(story["document"]["scenes"]) == 3
