"""Image refinement: the SDXL img2img graph, strength clamps and the endpoint."""

import time

import pytest

from app.config import Settings
from app.services import ffmpeg_service, image_service, media_service

PROJECT = {
    "title": "Refined Frame",
    "idea": "A potter finishes a lamp.",
    "language": "en",
    "aspect_ratio": "9:16",
    "target_duration_sec": 10,
    "style": "cinematic 3D render",
    "audience": "",
}


def _wait(client, job_id: str, timeout: float = 120.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        job = client.get(f"/api/jobs/{job_id}").json()
        if job["status"] in {"completed", "failed", "cancelled"}:
            return job
        time.sleep(0.1)
    raise AssertionError(f"job {job_id} did not finish")


def test_img2img_graph_samples_from_the_source_latent():
    workflow = image_service.sdxl_img2img_workflow(
        prompt="photorealistic 3D render",
        image_name="scene.png",
        width=768,
        height=1344,
        seed=7,
        checkpoint="sdxl.safetensors",
        strength=0.35,
    )

    classes = {node["class_type"] for node in workflow.values()}
    assert "LoadImage" in classes
    assert "VAEEncode" in classes
    assert "KSampler" in classes
    # A refinement must not start from an empty latent.
    assert not any(name.startswith(("EmptyLatentImage", "EmptySD3LatentImage")) for name in classes)
    sampler = next(node for node in workflow.values() if node["class_type"] == "KSampler")
    assert sampler["inputs"]["denoise"] == 0.35
    assert workflow["4"]["inputs"]["image"] == "scene.png"


def test_mock_refine_writes_a_project_sized_image(tmp_path):
    source = tmp_path / "source.png"
    source.write_bytes(b"source")
    out = tmp_path / "refined.png"

    info = image_service.refine(
        None,
        "mock",
        source_image=source,
        out_path=out,
        prompt="photorealistic 3D render",
        strength=1.4,  # clamped to the maximum
        width=540,
        height=960,
        seed_text="proj:scene-001:refine",
    )

    assert out.is_file()
    probe = ffmpeg_service.probe(out)
    assert (probe["width"], probe["height"]) == (540, 960)
    assert info["provider"] == "mock"
    assert info["strength"] == image_service.REFINE_MAX_STRENGTH


def test_refine_refuses_a_missing_source(tmp_path):
    with pytest.raises(image_service.ProviderUnavailable, match="missing on disk"):
        image_service.refine(
            None,
            "mock",
            source_image=tmp_path / "gone.png",
            out_path=tmp_path / "out.png",
            width=540,
            height=960,
        )


def test_comfyui_refine_explains_a_missing_sdxl_checkpoint(monkeypatch, tmp_path):
    source = tmp_path / "source.png"
    source.write_bytes(b"source")
    monkeypatch.setattr(
        image_service,
        "comfyui_status",
        lambda settings: {
            "available": True,
            "detail": "ComfyUI running",
            "models": [{"id": "z-image.safetensors", "engine": "z-image"}],
            "default_model": "z-image.safetensors",
        },
    )

    with pytest.raises(image_service.ProviderUnavailable, match="SDXL checkpoint"):
        image_service.refine(
            Settings(),
            "comfyui",
            source_image=source,
            out_path=tmp_path / "out.png",
            width=540,
            height=960,
        )


def test_comfyui_generate_and_refine_share_one_submit_helper(monkeypatch, tmp_path):
    """Both ComfyUI paths queue, download and crop through the same helper."""
    calls: list[tuple[str, set[str]]] = []
    monkeypatch.setattr(
        image_service,
        "comfyui_status",
        lambda settings: {
            "available": True,
            "detail": "running",
            "default_model": "sdxl.safetensors",
            "models": [{"id": "sdxl.safetensors", "engine": "checkpoint"}],
        },
    )

    def fake_submit(settings, workflow, *, out_path, prompt_text, width, height, action):
        calls.append((action, {node["class_type"] for node in workflow.values()}))
        out_path.write_bytes(b"png")
        return {
            "prompt_id": "p1",
            "width": width,
            "height": height,
            "prompt_file": "x.prompt.txt",
        }

    monkeypatch.setattr(image_service, "_comfyui_submit", fake_submit)
    monkeypatch.setattr(image_service, "_comfyui_upload", lambda url, source: "source.png")
    source = tmp_path / "src.png"
    source.write_bytes(b"src")
    settings = Settings()

    generated = image_service._generate_comfyui(
        settings, tmp_path / "a.png", width=540, height=960, prompt="film still"
    )
    refined = image_service._refine_comfyui(
        settings,
        tmp_path / "b.png",
        source,
        text="film still",
        model="",
        strength=0.4,
        width=540,
        height=960,
    )

    assert len(calls) == 2
    assert "EmptyLatentImage" in calls[0][1] and "LoadImage" not in calls[0][1]
    assert "LoadImage" in calls[1][1] and "EmptyLatentImage" not in calls[1][1]
    assert generated["prompt_id"] == refined["prompt_id"] == "p1"


def test_3d_style_spells_out_render_language():
    hint = media_service.style_render_hint("cinematic 3D render")
    assert "physically based" in hint
    assert "subsurface" in hint
    assert media_service.style_render_hint("anime style") != hint
    assert media_service.style_render_hint("") == ""


def test_refine_endpoint_registers_a_new_image_for_review(client, settings):
    project = client.post("/api/projects", json=PROJECT).json()
    _wait(
        client,
        client.post(
            f"/api/projects/{project['id']}/story/generate",
            json={"model": "mock", "scene_count": 1},
        ).json()["job_id"],
    )
    document = client.get(f"/api/projects/{project['id']}/story").json()["document"]
    scene = document["scenes"][0]

    image = _wait(
        client,
        client.post(
            f"/api/projects/{project['id']}/scenes/{scene['id']}/image",
            json={"provider": "mock"},
        ).json()["job_id"],
    )
    source_id = image["result"]["asset_id"]
    client.post(f"/api/projects/{project['id']}/media/{source_id}/approve")

    started = client.post(
        f"/api/projects/{project['id']}/scenes/{scene['id']}/image/refine",
        json={"provider": "mock", "strength": 0.45},
    )
    assert started.status_code == 202, started.text
    assert started.json()["source_asset_id"] == source_id

    job = _wait(client, started.json()["job_id"])
    assert job["status"] == "completed", job
    refined = job["result"]
    assert refined["asset_id"] != source_id
    assert refined["strength"] == 0.45

    assets = client.get(
        f"/api/projects/{project['id']}/media",
        params={"asset_type": "scene_image", "scene_id": scene["id"]},
    ).json()["assets"]
    new = next(item for item in assets if item["id"] == refined["asset_id"])
    assert new["status"] == "ready"
    assert new["settings"]["refined_from"] == source_id
    assert new["settings"]["strength"] == 0.45
    # The project's 3D style reaches the refinement prompt.
    assert "physically based" in new["prompt"]


def test_refine_needs_an_approved_image(client):
    project = client.post("/api/projects", json=PROJECT).json()
    _wait(
        client,
        client.post(
            f"/api/projects/{project['id']}/story/generate",
            json={"model": "mock", "scene_count": 1},
        ).json()["job_id"],
    )
    scene = client.get(f"/api/projects/{project['id']}/story").json()["document"]["scenes"][0]

    response = client.post(
        f"/api/projects/{project['id']}/scenes/{scene['id']}/image/refine",
        json={"provider": "mock"},
    )
    assert response.status_code == 409
    assert "approve" in response.json()["detail"].lower()
