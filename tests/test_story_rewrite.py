import json

from app.services import project_store, story_service

PROJECT = {
    "title": "Rewrite test",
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
    "characters": [{"id": "character-1", "name": "राम"}, {"id": "character-2", "name": "सीता"}],
    "scenes": [
        {
            "id": "scene-001",
            "title": "बार",
            "characters": ["character-1", "character-2"],
            "action": "दुई साथी बस्छन्।",
            "dialogue": [{"character_id": "character-1", "text": "आज धेरै पिउँ।"}],
            "visual_prompt": "two men at a bar at night",
        },
        {
            "id": "scene-002",
            "title": "सम्झना",
            "characters": ["character-1"],
            "action": "रामले पुरानो तस्बिर हेर्छ।",
            "dialogue": [{"character_id": "character-1", "text": "उनी कहाँ छिन्?"}],
            "visual_prompt": "a man holding an old photo, warm lamp light",
        },
    ],
}


def _document() -> story_service.StoryDocument:
    return story_service.parse_story(json.dumps(STORY, ensure_ascii=False), "ne")


def _seed(settings, project_id: str) -> story_service.StoryDocument:
    project = project_store.fetch_project(settings, project_id)
    document = _document()
    generated = story_service.GeneratedStory(
        document=document,
        raw=document.model_dump_json(),
        prompt="(test)",
        provider="mock",
        model="mock",
    )
    story_service.save_version(settings, project, generated, status="edited")
    return document


def test_rewrite_needs_an_existing_story(client):
    project = client.post("/api/projects", json=PROJECT).json()
    response = client.post(
        f"/api/projects/{project['id']}/story/rewrite",
        json={"provider": "mock", "model": "mock"},
    )
    assert response.status_code == 409
    assert "story" in response.json()["detail"].lower()


def test_rewrite_refuses_when_the_script_is_locked(client, settings):
    project = client.post("/api/projects", json=PROJECT).json()
    _seed(settings, project["id"])
    client.put(
        f"/api/projects/{project['id']}/locks", json={"kind": "script", "locked": True}
    )
    response = client.post(
        f"/api/projects/{project['id']}/story/rewrite",
        json={"provider": "mock", "model": "mock"},
    )
    assert response.status_code == 423
    assert "locked" in response.json()["detail"].lower()


def test_rewrite_refuses_an_unknown_scene_id(client, settings):
    project = client.post("/api/projects", json=PROJECT).json()
    _seed(settings, project["id"])
    response = client.post(
        f"/api/projects/{project['id']}/story/rewrite",
        json={"provider": "mock", "model": "mock", "scene_ids": ["scene-999"]},
    )
    assert response.status_code == 422


def test_merge_keeps_untouched_scenes_and_characters():
    original = _document()
    data = json.loads(json.dumps(STORY, ensure_ascii=False))
    data["scenes"][0]["title"] = "यो परिवर्तन लागू हुनु हुँदैन"
    data["scenes"][1]["title"] = "सम्झनाको झ्याल"
    data["characters"].append({"id": "character-3", "name": "कमल"})
    rewritten = story_service.parse_story(json.dumps(data, ensure_ascii=False), "ne")

    merged = story_service.merge_scene_rewrites(original, rewritten, ["scene-002"])

    assert merged.scenes[0].title == "बार"  # not a target, keeps the saved text
    assert merged.scenes[1].title == "सम्झनाको झ्याल"  # target, replaced
    assert [scene.id for scene in merged.scenes] == ["scene-001", "scene-002"]
    assert {character.id for character in merged.characters} == {
        "character-1",
        "character-2",
        "character-3",
    }
    assert merged.title == original.title


def test_rewrite_prompt_names_targets_and_carries_instruction():
    document = _document()
    prompt = story_service.build_rewrite_prompt(
        project_store_project(), document, ["scene-002"], "make the ending hurt more"
    )
    assert "scene-002" in prompt
    assert "scene-001" in prompt  # the untouched scene is still in the source JSON
    assert "make the ending hurt more" in prompt
    assert "ONLY" in prompt


def project_store_project():
    from app.models.project import Project

    return Project(
        id="00000000-0000-4000-8000-000000000000",
        title="Rewrite test",
        idea="Two friends drinking, one remembers an ex.",
        language="ne",
        aspect_ratio="9:16",
        target_duration_sec=60,
        style="cinematic animated drama",
        audience="",
        stage="DRAFT",
        archived=False,
        dir_name="rewrite-test",
        created_at="",
        updated_at="",
    )
