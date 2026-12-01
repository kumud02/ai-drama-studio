import json
import time

from app.services import project_store, story_service

PROJECT = {
    "title": "Character image test",
    "idea": "Two friends drinking, one remembers an ex.",
    "language": "ne",
    "aspect_ratio": "9:16",
    "target_duration_sec": 60,
    "style": "cinematic animated drama",
}

STORY = {
    "title": "परीक्षा",
    "language": "ne",
    "logline": "दुई साथी बसेर पुरानो प्रेम सम्झन्छन्।",
    "characters": [
        {
            "id": "character-1",
            "name": "नवीन",
            "role": "मुख्य भूमिका",
            "appearance": "छोटो कालो कपाल, सफा दारी।",
            "clothing": "नीलो डेनिम ज्याकेट।",
        }
    ],
    "scenes": [
        {
            "id": "scene-001",
            "title": "बार",
            "characters": ["character-1"],
            "action": "नवीन बस्छ।",
            "dialogue": [{"character_id": "character-1", "text": "आज धेरै पिउँ।"}],
            "visual_prompt": "a man at a bar at night",
        }
    ],
}


def _seed(settings, project_id: str) -> None:
    project = project_store.fetch_project(settings, project_id)
    document = story_service.parse_story(json.dumps(STORY, ensure_ascii=False), "ne")
    generated = story_service.GeneratedStory(
        document=document,
        raw=document.model_dump_json(),
        prompt="(test)",
        provider="mock",
        model="mock",
    )
    story_service.save_version(settings, project, generated, status="edited")


def test_character_reference_is_generated_and_approved(client, settings):
    project = client.post("/api/projects", json=PROJECT).json()
    _seed(settings, project["id"])

    response = client.post(
        f"/api/projects/{project['id']}/characters/character-1/image",
        json={"provider": "mock"},
    )
    assert response.status_code == 202
    job_id = response.json()["job_id"]

    job = {}
    for _ in range(200):
        job = client.get(f"/api/jobs/{job_id}").json()
        if job["status"] in {"completed", "failed", "cancelled"}:
            break
        time.sleep(0.05)
    assert job["status"] == "completed", job.get("error")

    assets = client.get(f"/api/projects/{project['id']}/media").json()["assets"]
    references = [
        asset
        for asset in assets
        if asset["asset_type"] == "character_reference"
        and asset["character_id"] == "character-1"
    ]
    assert references, "no reference image was stored"
    assert references[0]["status"] == "approved"
    assert references[0]["file_path"].startswith("characters/references/")


def test_character_image_rejects_an_unavailable_provider(client, settings):
    project = client.post("/api/projects", json=PROJECT).json()
    _seed(settings, project["id"])

    response = client.post(
        f"/api/projects/{project['id']}/characters/character-1/image",
        json={"provider": "midjourney"},
    )
    assert response.status_code == 409
