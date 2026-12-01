"""Character identity package: canonical traits, prompts and reference versions.

Backend only, mock media: the identity fields must reach both the reference
sheet prompt and every scene prompt, and approvals must produce a new version.
"""

from __future__ import annotations

import time

from app.services import (
    media_service,
    production_service,
    project_store,
    story_service,
)

PROJECT = {
    "title": "Identity Test",
    "idea": "A girl carries her grandmother's lamp.",
    "language": "en",
    "aspect_ratio": "9:16",
    "target_duration_sec": 10,
    "style": "cinematic 3D render",
    "audience": "",
}


def _wait(client, job_id: str, timeout: float = 60.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        job = client.get(f"/api/jobs/{job_id}").json()
        if job["status"] in {"completed", "failed", "cancelled"}:
            return job
        time.sleep(0.05)
    raise AssertionError("job did not finish")


def _setup(client, settings):
    project = client.post("/api/projects", json=PROJECT).json()
    project_id = project["id"]
    job = _wait(
        client,
        client.post(
            f"/api/projects/{project_id}/story/generate",
            json={"provider": "mock", "model": "mock", "scene_count": 2},
        ).json()["job_id"],
    )
    assert job["status"] == "completed"
    document = client.get(f"/api/projects/{project_id}/story").json()["document"]
    character = document["characters"][0]
    character["identity_notes"] = "a small scar under the left eye, hair in one braid"
    character["palette"] = "terracotta red, warm ochre, deep indigo"
    character["signature_props"] = "a brass oil lamp with three chips"
    document["scenes"][0]["characters"] = [character["id"]]
    saved = client.put(f"/api/projects/{project_id}/story", json={"document": document})
    assert saved.status_code == 200, saved.text
    stored = project_store.fetch_project(settings, project["id"])
    current = story_service.current_document(settings, stored)
    assert current is not None
    return stored, current


def _reference(settings, project, character_id: str, name: str) -> dict:
    return media_service.register(
        settings,
        project,
        asset_type="character_reference",
        file_path=f"characters/references/{name}.png",
        provider="mock",
        model="mock",
        prompt="seed",
        character_id=character_id,
        status="ready",
    )


def test_scene_prompt_carries_the_canonical_identity(client, settings):
    project, document = _setup(client, settings)

    prompt = media_service.build_image_prompt(document, document.scenes[0], project)

    assert "a small scar under the left eye, hair in one braid" in prompt
    assert "palette terracotta red, warm ochre, deep indigo" in prompt
    assert "always has a brass oil lamp with three chips" in prompt


def test_reference_prompt_carries_the_canonical_identity(client, settings):
    project, document = _setup(client, settings)
    character = document.characters[0]

    prompt = media_service.build_prompt(document, project, "character", None, character)

    assert "a small scar under the left eye, hair in one braid" in prompt
    assert "palette: terracotta red, warm ochre, deep indigo" in prompt
    assert "signature props: a brass oil lamp with three chips" in prompt


def test_reference_approval_bumps_a_version_and_keeps_old_ones(client, settings):
    project, document = _setup(client, settings)
    character_id = document.characters[0].id
    first = _reference(settings, project, character_id, "first")
    approved = client.post(f"/api/projects/{project.id}/media/{first['id']}/approve")
    assert approved.status_code == 200
    assert production_service.reference_version(approved.json()) == 1

    second = _reference(settings, project, character_id, "second")
    approved = client.post(f"/api/projects/{project.id}/media/{second['id']}/approve")
    assert approved.status_code == 200
    assert production_service.reference_version(approved.json()) == 2

    old = media_service.get_asset(settings, project.id, first["id"])
    assert old is not None
    assert production_service.reference_version(old) == 1
    assert old["status"] == "ready"  # demoted, not deleted: the version history stays
    # A new approved version is a new dependency identity for scene images.
    fingerprints = production_service.reference_fingerprints(
        settings, project, document.scenes[0]
    )
    assert fingerprints and fingerprints[0].startswith(f"{second['id']}:")
