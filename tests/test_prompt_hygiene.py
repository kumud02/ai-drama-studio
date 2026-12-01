"""Prompts and spoken text must not leak internal ids or speaker labels."""

from app.models.story import Scene, StoryCharacter, StoryDocument
from app.models.project import Project
from app.services import media_service, production_service, scene_media_service
from app.services.narration_service import scene_text as _scene_text


def _document() -> StoryDocument:
    return StoryDocument(
        title="The Key",
        language="en",
        characters=[
            StoryCharacter(id="character-1", name="Liam", appearance="short brown hair")
        ],
        scenes=[
            Scene(
                id="scene-001",
                title="The Discovery",
                characters=["character-1"],
                dialogue=[{"character_id": "character-1", "text": "It's familiar."}],
                narration="",
                visual_prompt="Liam (character-1) kneels by a door in scene-001.",
            )
        ],
    )


def test_image_prompt_drops_internal_ids():
    project = Project(
        id="00000000-0000-4000-8000-000000000000",
        title="The Key",
        idea="x",
        language="en",
        aspect_ratio="9:16",
        target_duration_sec=60,
        style="cinematic drama",
        audience="",
        stage="DRAFT",
        archived=False,
        dir_name="probe",
        created_at="",
        updated_at="",
    )
    document = _document()
    prompt = media_service.build_image_prompt(document, document.scenes[0], project)
    assert "character-1" not in prompt
    assert "scene-001" not in prompt
    assert "Liam" in prompt
    assert " (" not in prompt.split("Liam")[1][:3]


def test_clean_prompt_drops_capitalized_ids():
    text = media_service.clean_prompt("Character-2 (KEKE) waits by Scene-3 for Character-2.")

    assert "character-2" not in text.lower()
    assert "scene-3" not in text.lower()
    assert "KEKE" in text


def test_clip_prompt_drops_capitalized_ids_from_the_frame():
    scene = Scene(id="scene-1", action="she turns to the window")
    frame = {"prompt": "Character-2 (LUCAS, late 20s) sits on the bench. Warm shop light."}

    prompt = scene_media_service.clip_prompt(scene, frame)

    assert "character-2" not in prompt.lower()
    assert "LUCAS" in prompt


def test_truncate_prompt_ends_on_a_sentence():
    text = "Two friends sit on a bench outside the shop at night. " * 40

    cut = media_service.truncate_prompt(text.strip())

    assert len(cut) <= media_service.PROMPT_LIMIT
    assert cut.endswith(".")
    assert text.strip().startswith(cut)


def test_truncate_prompt_never_splits_a_word():
    words = "benchlight " * 200  # one unbroken clause: only spaces to cut at

    cut = media_service.truncate_prompt(words.strip())

    assert len(cut) <= media_service.PROMPT_LIMIT
    assert cut.rstrip(".").split(" ")[-1] == "benchlight"


def test_clip_prompt_stays_within_the_engine_limit():
    scene = Scene(id="scene-1", action="she runs", camera="wide", shot="tracking")
    frame = {"prompt": "A narrow alley at night, wet stone. " * 40}

    prompt = scene_media_service.clip_prompt(scene, frame)

    assert len(prompt) <= media_service.PROMPT_LIMIT
    assert prompt.endswith(".")


def test_prompt_cleanup_alone_keeps_existing_images_current():
    # What an approved image stored when ids were not case-cleaned yet.
    stored = {
        "kind": "scene_image",
        "prompt": "Character-2 (KEKE) sits on the bench with (character-1).",
        "style": "cinematic animated drama",
        "aspect_ratio": "9:16",
        "provider": "mock",
        "model": "",
        "references": [],
        "prompt_auto": True,
    }
    asset = {
        "id": "asset-1",
        "asset_type": "scene_image",
        "status": "approved",
        "settings": {"inputs": stored},
    }
    rewritten = {**stored, "prompt": media_service.clean_prompt(stored["prompt"])}

    assert production_service.is_current(asset, rewritten)
    changed = {**rewritten, "prompt": rewritten["prompt"] + " A dog barks."}
    assert not production_service.is_current(asset, changed)


def test_voice_text_has_no_speaker_labels():
    document = _document()
    text = _scene_text(document.scenes[0], document)
    assert text == "It's familiar."
    assert "Liam:" not in text


def test_voice_text_drops_stage_directions():
    document = _document()
    scene = document.scenes[0]
    scene.dialogue[0].text = "(Whispering) It's familiar."
    assert _scene_text(scene, document) == "It's familiar."
