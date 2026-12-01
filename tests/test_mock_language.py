import time


def _generate(client, language: str) -> dict:
    project = client.post(
        "/api/projects",
        json={"title": "Sample", "idea": "x", "language": language, "target_duration_sec": 10},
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
    assert job["status"] == "completed", job
    return client.get(f"/api/projects/{project['id']}/story").json()["document"]


def test_mock_story_is_english_for_english_projects(client):
    document = _generate(client, "en")
    assert document["title"] == "The Last Bus"
    assert document["scenes"][0]["title"] == "The Empty Bus Stand"
    dialogue = document["scenes"][0]["dialogue"][0]["text"]
    assert "wait" in dialogue.lower()
    assert "ग" not in dialogue


def test_mock_story_is_nepali_for_nepali_projects(client):
    document = _generate(client, "ne")
    assert document["title"] == "गाउँको चिठ्ठी"
    dialogue = document["scenes"][0]["dialogue"][0]["text"]
    assert not dialogue.isascii()
