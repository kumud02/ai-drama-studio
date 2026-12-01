"""Phase 1 production state: fingerprints, reuse checks and scoped invalidation.

These tests never call an engine: generation is injected, so they assert the
decision ("reuse", "generate once", "skip because locked") rather than
rendering anything.
"""

from __future__ import annotations

import time
import uuid


from app.services import media_service, production_service, project_store, story_service

PROJECT = {
    "title": "Production Test",
    "idea": "A girl finds a lamp.",
    "language": "en",
    "aspect_ratio": "9:16",
    "target_duration_sec": 30,
    "style": "cinematic 3D render",
    "audience": "family",
}


def _wait(client, job_id: str, timeout: float = 20.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        job = client.get(f"/api/jobs/{job_id}").json()
        if job["status"] in {"completed", "failed", "cancelled"}:
            return job
        time.sleep(0.05)
    raise AssertionError("job did not finish in time")


def _setup(client, settings):
    project = client.post("/api/projects", json=PROJECT).json()
    project_id = project["id"]
    created = client.post(
        f"/api/projects/{project_id}/story/generate",
        json={"provider": "mock", "model": "mock", "scene_count": 2},
    )
    assert created.status_code == 202, created.text
    assert _wait(client, created.json()["job_id"])["status"] == "completed"

    document = client.get(f"/api/projects/{project_id}/story").json()["document"]
    document["scenes"][0]["characters"] = ["character-1"]
    document["scenes"][0]["narration"] = "First line of the scene."
    document["scenes"][0]["visual_prompt"] = "A clay lamp on a dark shelf."
    document["scenes"][1]["characters"] = ["character-2"]
    document["scenes"][1]["narration"] = "Second line of the scene."
    document["scenes"][1]["visual_prompt"] = "A potter's wheel at dawn."
    saved = client.put(f"/api/projects/{project_id}/story", json={"document": document})
    assert saved.status_code == 200, saved.text
    return _fresh(settings, project_id)


def _fresh(settings, project_id: str):
    project = project_store.fetch_project(settings, project_id)
    document = story_service.current_document(settings, project)
    assert document is not None
    return project, document


def _scene(document, scene_id: str):
    return next(scene for scene in document.scenes if scene.id == scene_id)


def _register(
    settings,
    project,
    asset_type: str,
    *,
    scene_id: str | None = None,
    character_id: str | None = None,
    status: str = "approved",
    inputs: dict | None = None,
    options: dict | None = None,
    model: str = "",
) -> dict:
    asset = media_service.register(
        settings,
        project,
        asset_type=asset_type,
        file_path=f"assets/{uuid.uuid4().hex}",
        provider="mock",
        model=model,
        prompt="seed",
        scene_id=scene_id,
        character_id=character_id,
        status=status,
        options=options or {},
    )
    if inputs is not None:
        asset = production_service.stamp(settings, project.id, asset, inputs)
    return asset


def _ref(settings, project, character_id: str, model: str, status: str = "approved"):
    return _register(
        settings,
        project,
        "character_reference",
        character_id=character_id,
        model=model,
        status=status,
    )


def _image_for(settings, project, document, scene, *, provider="mock", status="approved"):
    inputs = production_service.scene_image_inputs(
        settings, project, scene, provider=provider, model="", document=document
    )
    return _register(
        settings, project, "scene_image", scene_id=scene.id, status=status, inputs=inputs
    )


def _clip_for(settings, project, scene, image, *, status="approved"):
    inputs = production_service.clip_inputs(
        source_image_id=image["id"],
        source_image_fingerprint=production_service.fingerprint_of(image),
        prompt="slow push in",
        action="walk",
        provider="mock",
        model="",
        duration_sec=5.0,
        prompt_auto=False,
    )
    return _register(
        settings, project, "scene_clip", scene_id=scene.id, status=status, inputs=inputs
    )


def _status(settings, project, asset_id: str) -> str:
    asset = media_service.get_asset(settings, project.id, asset_id)
    assert asset is not None
    return asset["status"]


def _no_generation():
    def generate():
        raise AssertionError("the engine must not be called for a current asset")

    return generate


# --------------------------------------------------------------------------- #
# Reuse
# --------------------------------------------------------------------------- #

def test_current_scene_image_is_reused_without_calling_the_engine(client, settings):
    project, document = _setup(client, settings)
    scene = _scene(document, "scene-001")
    image = _image_for(settings, project, document, scene)

    result = production_service.ensure_scene_image(
        settings, project, document, scene,
        provider="mock", model="", prompt="", generate=_no_generation(),
    )

    assert result["action"] == "reused"
    assert result["asset"]["id"] == image["id"]
    assert result["fingerprint"] == production_service.fingerprint_of(image)


def test_legacy_approved_image_is_adopted_instead_of_redrawn(client, settings):
    project, document = _setup(client, settings)
    scene = _scene(document, "scene-001")
    legacy = _register(settings, project, "scene_image", scene_id=scene.id)
    assert production_service.inputs_of(legacy) == {}

    result = production_service.ensure_scene_image(
        settings, project, document, scene,
        provider="mock", model="", prompt="", generate=_no_generation(),
    )

    assert result["action"] == "reused"
    assert result.get("adopted") is True
    assert production_service.inputs_of(result["asset"])


def test_changed_inputs_mark_the_old_image_stale_and_generate_once(client, settings):
    project, document = _setup(client, settings)
    scene = _scene(document, "scene-001")
    old = _image_for(settings, project, document, scene)

    new_asset = _register(
        settings, project, "scene_image", scene_id=scene.id, status="ready"
    )
    calls: list[int] = []

    def generate():
        calls.append(1)
        return new_asset

    result = production_service.ensure_scene_image(
        settings, project, document, scene,
        provider="draw-things", model="flux", prompt="a different look", generate=generate,
    )

    assert result["action"] == "generated"
    assert len(calls) == 1
    assert _status(settings, project, old["id"]) == "stale"
    stale = media_service.get_asset(settings, project.id, old["id"])
    assert stale is not None
    assert "changed" in stale["settings"]["stale_reason"]
    assert result["stale"] == [old["id"]]


def test_locked_image_is_skipped_never_staled_or_regenerated(client, settings):
    project, document = _setup(client, settings)
    scene = _scene(document, "scene-001")
    image = _image_for(settings, project, document, scene)
    client.put(
        f"/api/projects/{project.id}/locks",
        json={"kind": "image", "target_id": scene.id, "locked": True},
    )

    result = production_service.ensure_scene_image(
        settings, project, document, scene,
        provider="draw-things", model="flux", prompt="another look",
        generate=_no_generation(),
    )

    assert result["action"] == "skipped"
    assert result["reason"] == "locked"
    assert _status(settings, project, image["id"]) == "approved"


# --------------------------------------------------------------------------- #
# Scoped invalidation
# --------------------------------------------------------------------------- #

def test_style_change_stales_images_clips_and_auto_music_only(client, settings):
    project, document = _setup(client, settings)
    scene = _scene(document, "scene-001")
    image = _image_for(settings, project, document, scene)
    clip = _clip_for(settings, project, scene, image)
    voice = _register(
        settings, project, "narration", scene_id=scene.id,
        inputs=production_service.voice_inputs(
            text="First line of the scene.", provider="mock", model="",
            voice="v1", language="en", speed=1.0,
        ),
    )
    subtitle = _register(
        settings, project, "subtitle", scene_id=scene.id,
        inputs=production_service.subtitle_inputs(
            text="1\n00:00:00,000 --> 00:00:02,000\nFirst line",
            provider="generated", model="srt", scene_hash="h",
        ),
    )
    music = _register(
        settings, project, "music",
        inputs=production_service.music_inputs(
            style=project.style, duration_sec=30.0, auto=True
        ),
    )

    response = client.patch(
        f"/api/projects/{project.id}", json={"style": "watercolor storybook"}
    )
    assert response.status_code == 200

    assert _status(settings, project, image["id"]) == "stale"
    assert _status(settings, project, clip["id"]) == "stale"
    assert _status(settings, project, music["id"]) == "stale"
    assert _status(settings, project, voice["id"]) == "approved"
    assert _status(settings, project, subtitle["id"]) == "approved"


def test_character_reference_change_stales_only_that_characters_scenes(client, settings):
    project, document = _setup(client, settings)
    _ref(settings, project, "character-1", model="ref-a")
    _ref(settings, project, "character-2", model="ref-b")
    first = _scene(document, "scene-001")
    second = _scene(document, "scene-002")
    first_image = _image_for(settings, project, document, first)
    first_clip = _clip_for(settings, project, first, first_image)
    second_image = _image_for(settings, project, document, second)
    second_clip = _clip_for(settings, project, second, second_image)

    replacement = _ref(settings, project, "character-1", model="ref-a2", status="ready")
    approved = client.post(f"/api/projects/{project.id}/media/{replacement['id']}/approve")
    assert approved.status_code == 200

    assert _status(settings, project, first_image["id"]) == "stale"
    assert _status(settings, project, first_clip["id"]) == "stale"
    assert _status(settings, project, second_image["id"]) == "approved"
    assert _status(settings, project, second_clip["id"]) == "approved"


def test_script_save_stales_only_the_edited_scene(client, settings):
    project, document = _setup(client, settings)
    first = _scene(document, "scene-001")
    second = _scene(document, "scene-002")
    first_image = _image_for(settings, project, document, first)
    second_image = _image_for(settings, project, document, second)
    first_voice = _register(
        settings, project, "narration", scene_id=first.id,
        inputs=production_service.voice_inputs(
            text=production_service.speech_text(first), provider="mock", model="",
            voice="v1", language="en", speed=1.0,
        ),
    )
    first_subtitle = _register(
        settings, project, "subtitle", scene_id=first.id,
        inputs=production_service.subtitle_inputs(
            text="srt", provider="generated", model="srt",
            scene_hash=production_service.scene_hash(first),
        ),
    )
    second_voice = _register(
        settings, project, "narration", scene_id=second.id,
        inputs=production_service.voice_inputs(
            text=production_service.speech_text(second), provider="mock", model="",
            voice="v1", language="en", speed=1.0,
        ),
    )

    edited = client.get(f"/api/projects/{project.id}/story").json()["document"]
    edited["scenes"][0]["narration"] = "A completely different first line."
    edited["scenes"][0]["visual_prompt"] = "A lamp in bright sunlight."
    assert (
        client.put(f"/api/projects/{project.id}/story", json={"document": edited}).status_code
        == 200
    )

    assert _status(settings, project, first_image["id"]) == "stale"
    assert _status(settings, project, first_voice["id"]) == "stale"
    assert _status(settings, project, first_subtitle["id"]) == "stale"
    assert _status(settings, project, second_image["id"]) == "approved"
    assert _status(settings, project, second_voice["id"]) == "approved"


# --------------------------------------------------------------------------- #
# Voice / subtitles / music ensure
# --------------------------------------------------------------------------- #

def test_voice_subtitle_and_music_ensure_reuse_then_regenerate(client, settings):
    project, document = _setup(client, settings)
    scene = _scene(document, "scene-001")

    voice_inputs = production_service.voice_inputs(
        text="First line of the scene.", provider="mock", model="",
        voice="v1", language="en", speed=1.0,
    )
    voice = _register(settings, project, "narration", scene_id=scene.id, inputs=voice_inputs)
    reused = production_service.ensure_voice(
        settings, project, scene_id=scene.id, inputs=voice_inputs,
        generate=_no_generation(),
    )
    assert reused["action"] == "reused"
    assert reused["asset"]["id"] == voice["id"]

    changed_voice = production_service.voice_inputs(
        text="A new spoken line.", provider="mock", model="",
        voice="v1", language="en", speed=1.0,
    )
    replacement = _register(
        settings, project, "narration", scene_id=scene.id, status="ready"
    )
    regenerated = production_service.ensure_voice(
        settings, project, scene_id=scene.id, inputs=changed_voice,
        generate=lambda: replacement,
    )
    assert regenerated["action"] == "generated"
    assert _status(settings, project, voice["id"]) == "stale"

    subtitle_inputs = production_service.subtitle_inputs(
        text="srt one", provider="generated", model="srt", scene_hash="h1"
    )
    subtitle = _register(settings, project, "subtitle", scene_id=scene.id, inputs=subtitle_inputs)
    assert (
        production_service.ensure_subtitle(
            settings, project, scene_id=scene.id, inputs=subtitle_inputs,
            generate=_no_generation(),
        )["asset"]["id"]
        == subtitle["id"]
    )

    music_inputs = production_service.music_inputs(
        style=project.style, duration_sec=30.0, auto=False
    )
    music = _register(settings, project, "music", inputs=music_inputs)
    assert (
        production_service.ensure_music(
            settings, project, inputs=music_inputs, generate=_no_generation()
        )["asset"]["id"]
        == music["id"]
    )
    new_music = _register(settings, project, "music", status="ready")
    result = production_service.ensure_music(
        settings, project,
        inputs=production_service.music_inputs(
            style="different", duration_sec=30.0, auto=False
        ),
        generate=lambda: new_music,
    )
    assert result["action"] == "generated"
    assert _status(settings, project, music["id"]) == "stale"
