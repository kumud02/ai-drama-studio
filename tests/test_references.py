"""Character reference inheritance for multi-character scenes.

Mock generation only: the engine call is replaced, so these tests check which
reference sheets are resolved and how generation degrades when an engine cannot
take several at once.
"""

from __future__ import annotations

import time

from app.services import (
    image_service,
    media_service,
    production_service,
    project_store,
    scene_media_service,
)

PROJECT = {
    "title": "Reference Test",
    "idea": "A girl and her grandmother rebuild a lamp.",
    "language": "en",
    "aspect_ratio": "9:16",
    "target_duration_sec": 10,
    "style": "cinematic 3D render",
    "audience": "",
}

PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c489"
    "0000000a49444154789c6300010000050001"
)


def _wait(client, job_id: str, timeout: float = 120.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        job = client.get(f"/api/jobs/{job_id}").json()
        if job["status"] in {"completed", "failed", "cancelled"}:
            return job
        time.sleep(0.05)
    raise AssertionError("job did not finish")


def _setup(client, settings):
    project = client.post("/api/projects", json=PROJECT).json()
    job = _wait(
        client,
        client.post(
            f"/api/projects/{project['id']}/story/generate",
            json={"provider": "mock", "model": "mock", "scene_count": 2},
        ).json()["job_id"],
    )
    assert job["status"] == "completed"
    document = client.get(f"/api/projects/{project['id']}/story").json()["document"]
    cast = [character["id"] for character in document["characters"]][:2]
    document["scenes"][0]["characters"] = cast
    saved = client.put(f"/api/projects/{project['id']}/story", json={"document": document})
    assert saved.status_code == 200, saved.text
    stored = project_store.fetch_project(settings, project["id"])
    return stored, story_service_document(settings, stored), cast


def story_service_document(settings, project):
    from app.services import story_service

    document = story_service.current_document(settings, project)
    assert document is not None
    return document


def _reference(settings, project, character_id: str, *, approved: bool = True) -> dict:
    root = media_service.project_root(settings, project)
    path = root / "characters" / "references" / f"{character_id}.png"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(PNG)
    asset = media_service.register(
        settings,
        project,
        asset_type="character_reference",
        file_path=f"characters/references/{character_id}.png",
        provider="mock",
        model=f"{character_id}-model",
        prompt=f"reference for {character_id}",
        character_id=character_id,
        status="approved" if approved else "ready",
    )
    return asset


def test_scene_resolves_every_approved_cast_member_in_cast_order(client, settings):
    project, document, cast = _setup(client, settings)
    first = _reference(settings, project, cast[0])
    second = _reference(settings, project, cast[1])
    _reference(settings, project, cast[0], approved=False)  # newer but unapproved

    references = scene_media_service.scene_references(
        settings, project, document, document.scenes[0]
    )

    assert [path.name for path in references] == [
        f"{cast[0]}.png",
        f"{cast[1]}.png",
    ]
    assert first["id"] and second["id"]


def test_generation_degrades_from_all_references_to_the_lead_then_none(
    client, settings, monkeypatch
):
    project, document, cast = _setup(client, settings)
    _reference(settings, project, cast[0])
    _reference(settings, project, cast[1])
    attempts: list[int] = []

    def fake_generate(
        settings_, provider, *, out_path, width, height, seed_text,
        prompt="", model="", reference_images=None,
    ):
        count = len(reference_images or [])
        attempts.append(count)
        if count > 1:
            raise image_service.ProviderUnavailable("backend rejects several references")
        out_path.write_bytes(PNG)
        return {
            "width": width,
            "height": height,
            "model": "patched-model",
            "references": count,
        }

    monkeypatch.setattr(image_service, "generate", fake_generate)

    asset = scene_media_service.generate_scene_image(
        settings, project, document, document.scenes[0], "draw-things", "", ""
    )

    assert attempts[:2] == [2, 1]
    assert asset["settings"]["references"] == 1
    assert len(asset["settings"]["reference_images"]) == 1
    # Only the lead's sheet was actually used, so only its fingerprint is recorded.
    assert asset["settings"]["inputs"]["references"] == [
        production_service.reference_fingerprints(settings, project, document.scenes[0])[0]
    ]


def test_unapproved_reference_is_never_sent_to_the_engine(client, settings, monkeypatch):
    project, document, cast = _setup(client, settings)
    _reference(settings, project, cast[0])
    _reference(settings, project, cast[1], approved=False)
    seen: list[int] = []

    def fake_generate(
        settings_, provider, *, out_path, width, height, seed_text,
        prompt="", model="", reference_images=None,
    ):
        seen.append(len(reference_images or []))
        out_path.write_bytes(PNG)
        return {"width": width, "height": height, "model": "patched-model"}

    monkeypatch.setattr(image_service, "generate", fake_generate)
    scene = document.scenes[0]

    asset = scene_media_service.generate_scene_image(
        settings, project, document, scene, "mock", "", ""
    )

    assert seen == [1]
    assert asset["settings"]["inputs"]["references"] == [
        production_service.reference_fingerprints(settings, project, scene)[0]
    ]
