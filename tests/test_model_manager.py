"""Hardware, registry, compatibility, recommendations, benchmarks and storage."""

from __future__ import annotations

import time

from app.database import init_db
from app.services import (
    benchmark_service,
    hardware_service,
    model_manager,
    model_registry,
    model_selection,
)

GB = 1024**3


def _spec(**fields) -> model_registry.ModelSpec:
    base = dict(
        id="fake",
        name="Fake model",
        category="image",
        provider="fake",
        quality="standard",
        installed=True,
    )
    base.update(fields)
    return model_registry.ModelSpec(**base)


def test_ram_profiles_follow_the_model_table():
    assert hardware_service.profile_for_ram(8)["id"] == "lightweight"
    assert hardware_service.profile_for_ram(16)["id"] == "compact"
    assert hardware_service.profile_for_ram(24)["id"] == "compact_small"
    assert hardware_service.profile_for_ram(32)["id"] == "medium_high"
    assert hardware_service.profile_for_ram(36)["id"] == "high"
    assert hardware_service.profile_for_ram(48)["id"] == "high"
    assert hardware_service.profile_for_ram(64)["id"] == "full"


def test_hardware_report_has_real_resources(settings):
    report = hardware_service.report(settings)
    assert report["device_type"]
    assert report["chip"]
    assert report["ram_bytes"] > 0
    assert report["ram_gb"] > 0
    assert report["storage"]["free_bytes"] > 0
    assert report["storage"]["total_bytes"] >= report["storage"]["free_bytes"]
    assert report["profile"]["id"] in {
        "lightweight",
        "compact",
        "compact_small",
        "medium_high",
        "high",
        "full",
    }
    assert report["metal"]["available"] in (True, False, None)


def test_registry_never_presents_unverified_models_as_usable(settings):
    models = {spec.id: spec for spec in model_registry.list_models(settings)}
    for model_id in (
        "hailuo-h3-full",
        "hailuo-h3-compact",
        "hailuo-h3-smallest",
        "hailuo-h3-smallest-ltx",
        "flux-3-klein",
        "minimax-h3-image",
        "ming-image-0.2",
    ):
        model = models[model_id]
        assert model.integration == "not_integrated", model_id
        assert model.installed is False, model_id
    assert models["hailuo-h3-full"].download_bytes == int(round(75.4 * GB))
    assert models["hailuo-h3-smallest-ltx"].dependencies == ("LTX-2.5",)
    assert models["hailuo-h3-compact"].size_is_estimate is True
    assert "text_in_image" in models["ming-image-0.2"].capabilities
    assert "transparent" in models["ming-image-0.2"].capabilities


def test_compatibility_uses_ram_storage_and_integration():
    hardware = {"ram_gb": 16, "storage": {"free_bytes": 100 * GB}}

    too_big = _spec(min_ram_gb=32, download_bytes=10 * GB)
    verdict = model_manager.compatibility(too_big, hardware)
    assert verdict["status"] == "incompatible_ram"
    assert verdict["compatible"] is False

    no_space = _spec(min_ram_gb=8, download_bytes=90 * GB, installed=False)
    verdict = model_manager.compatibility(no_space, hardware)
    assert verdict["status"] == "insufficient_storage"
    assert "Insufficient storage" in verdict["reasons"][0]

    unavailable = _spec(integration="not_integrated", download_bytes=10 * GB)
    verdict = model_manager.compatibility(unavailable, hardware)
    assert verdict["status"] == "not_integrated"
    assert verdict["compatible"] is False

    ready = _spec(installed=True)
    verdict = model_manager.compatibility(ready, hardware)
    assert verdict["status"] == "installed"
    assert verdict["compatible"] is True


def test_storage_requirement_includes_staging_space():
    spec = _spec(installed=False, download_bytes=20 * GB)
    assert model_manager.required_bytes(spec) == 25 * GB
    assert model_manager.required_bytes(_spec(installed=True, download_bytes=20 * GB)) == 0


def test_storage_plan_reclaims_only_named_installed_models(settings, monkeypatch):
    target = _spec(
        id="target",
        installed=False,
        download_bytes=75 * GB,
        integration="integrated",
    )
    old = _spec(id="old", installed=True, installed_bytes=20 * GB)
    unrelated = _spec(id="unrelated", installed=True, installed_bytes=50 * GB)
    monkeypatch.setattr(
        model_registry, "list_models", lambda settings: [target, old, unrelated]
    )
    monkeypatch.setattr(
        hardware_service,
        "report",
        lambda settings: {"ram_gb": 16, "storage": {"free_bytes": 31 * GB}},
    )

    plan = model_manager.storage_plan(settings, "target", ["old"])

    assert plan["download_bytes"] == 75 * GB
    assert plan["staging_bytes"] == int(75 * GB * 0.25)
    assert plan["reclaim_bytes"] == 20 * GB
    assert plan["deleted_before_download"] is False
    assert plan["removal_requires_confirmation"] is True
    assert plan["removing"] == ["old"]
    assert plan["enough"] is False
    assert any("Insufficient storage" in blocker for blocker in plan["blockers"])


def test_recommendation_prefers_an_installed_compatible_model(settings, monkeypatch):
    init_db(settings)
    installed = _spec(
        id="installed-video",
        name="Installed video",
        category="video",
        provider="ltx-video",
        quality="lightweight",
        installed=True,
        capabilities=("image_to_video",),
    )
    unverified = _spec(
        id="unverified-video",
        name="Unverified video",
        category="video",
        provider="hailuo",
        download_bytes=75 * GB,
        integration="not_integrated",
    )
    monkeypatch.setattr(
        model_registry, "list_models", lambda settings: [installed, unverified]
    )
    monkeypatch.setattr(
        hardware_service,
        "report",
        lambda settings: {
            "ram_gb": 16,
            "storage": {"free_bytes": 500 * GB},
            "profile": {"id": "compact"},
        },
    )

    result = model_manager.recommend(settings, "video_clip")

    assert result["model"]["id"] == "installed-video"
    assert [preset["id"] for preset in result["presets"]] == ["draft", "standard", "high"]
    high = next(preset for preset in result["presets"] if preset["id"] == "high")
    assert high["available"] is False  # 16 GB Mac: high quality stays off


def test_recommendation_says_so_when_a_task_has_no_integrated_model(settings, monkeypatch):
    init_db(settings)
    design = _spec(
        id="design",
        name="Design model",
        category="image",
        provider="ming",
        integration="not_integrated",
        capabilities=("text_in_image", "typography"),
    )
    monkeypatch.setattr(model_registry, "list_models", lambda settings: [design])
    monkeypatch.setattr(
        hardware_service,
        "report",
        lambda settings: {"ram_gb": 16, "storage": {"free_bytes": 100 * GB}},
    )

    result = model_manager.recommend(settings, "poster")

    assert result["model"] is None
    assert "Not integrated" in result["reason"]


def test_benchmarks_record_and_estimate_from_local_runs(settings):
    init_db(settings)
    benchmark_service.record(settings, "ltx-video", "video", width=1080, height=1920, frames=121, duration_ms=180_000)
    benchmark_service.record(settings, "ltx-video", "video", width=1080, height=1920, frames=121, duration_ms=200_000)

    estimate = benchmark_service.estimate(
        settings, "ltx-video", "video", width=1080, height=1920, frames=121
    )
    assert estimate == {"seconds": 190.0, "samples": 2, "basis": "exact"}
    assert benchmark_service.estimate(settings, "unknown", "video") is None
    assert "190.0s" in benchmark_service.estimate_text(estimate)
    assert "Unknown" in benchmark_service.estimate_text(None)


def test_models_drawer_and_script_are_served(client):
    page = client.get("/")
    assert 'id="models-drawer"' in page.text
    assert 'id="models-open"' in page.text
    assert "/static/js/models.js" in page.text
    assert client.get("/static/js/models.js").status_code == 200


def test_models_api_reports_hardware_and_registry(client):
    body = client.get("/api/models/registry").json()
    assert body["hardware"]["ram_gb"] > 0
    assert body["summary"]["total"] == len(body["models"])
    ids = {model["id"] for model in body["models"]}
    assert {"hailuo-h3-compact", "ming-image-0.2", "ltx-video", "mock-image"} <= ids
    compact = next(model for model in body["models"] if model["id"] == "hailuo-h3-compact")
    assert compact["status"] == "not_integrated"
    assert compact["compatible"] is False
    assert compact["estimate"] is None
    assert any(task["id"] == "video_clip" for task in body["tasks"])


def test_models_api_recommends_and_reports_unknown_estimates(client):
    body = client.get("/api/models/recommended?task=video_clip").json()
    assert body["model"] is not None
    assert body["model"]["category"] == "video"
    assert len(body["presets"]) == 3

    unknown = client.get(
        "/api/models/estimate?model_id=ltx-video&kind=video&frames=121"
    ).json()
    assert unknown["estimate"] is None
    assert "Unknown" in unknown["estimate_text"]


def test_install_refuses_unverified_models(client):
    response = client.post("/api/models/hailuo-h3-compact/install")
    assert response.status_code == 409
    body = response.json()
    assert body["status"] == "not_integrated"
    assert "not integrated" in body["detail"].lower()


def test_switch_plan_never_deletes_and_blocks_unavailable_targets(client):
    response = client.post(
        "/api/models/switch",
        json={"target_model_id": "hailuo-h3-compact", "remove_model_ids": []},
    )
    assert response.status_code == 409
    plan = response.json()
    assert plan["deleted_before_download"] is False
    assert plan["removal_requires_confirmation"] is True
    assert any("not integrated" in blocker.lower() for blocker in plan["blockers"])


def _recommend_mock(settings, task, **kwargs):
    return {
        "task": task,
        "model": {
            "id": "mock-image" if task != "video_clip" else "mock-clip",
            "name": "Mock engine",
            "provider": "mock",
            "category": "video" if task == "video_clip" else "image",
            "runtime_model": "",
        },
        "reason": "Installed on this Mac and compatible.",
    }


def _project(client) -> dict:
    response = client.post(
        "/api/projects",
        json={
            "title": "Defaults",
            "idea": "A short test scene.",
            "language": "en",
            "aspect_ratio": "9:16",
            "target_duration_sec": 10,
            "style": "cinematic",
            "audience": "",
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


def _project_with_scene(client):
    project = _project(client)
    started = client.post(
        f"/api/projects/{project['id']}/story/generate",
        json={"model": "mock", "scene_count": 1},
    )
    assert _wait(client, started.json()["job_id"])["status"] == "completed"
    document = client.get(f"/api/projects/{project['id']}/story").json()["document"]
    return project, document["scenes"][0]["id"]


def test_selection_prefers_scene_override_then_project_then_recommendation(
    client, settings, monkeypatch
):
    project, scene_id = _project_with_scene(client)
    project_id = project["id"]
    monkeypatch.setattr(model_manager, "recommend", _recommend_mock)

    picked = model_selection.resolve(
        settings, project_id, scene_id, "scene_image", available={"mock", "draw-things"}
    )
    assert picked == {
        "task": "scene_image",
        "provider": "mock",
        "model": "",
        "source": "recommended",
        "reason": "Recommended: Mock engine.",
    }

    client.put(
        f"/api/projects/{project_id}/generation-settings",
        json={"defaults": {"image_provider": "draw-things", "image_model": "project.ckpt"}},
    )
    picked = model_selection.resolve(
        settings, project_id, scene_id, "scene_image", available={"mock", "draw-things"}
    )
    assert (picked["provider"], picked["model"], picked["source"]) == (
        "draw-things",
        "project.ckpt",
        "project",
    )

    client.put(
        f"/api/projects/{project_id}/generation-settings",
        json={"scenes": {scene_id: {"image_provider": "mock", "image_model": "scene.ckpt"}}},
    )
    picked = model_selection.resolve(
        settings, project_id, scene_id, "scene_image", available={"mock", "draw-things"}
    )
    assert (picked["provider"], picked["model"], picked["source"]) == (
        "mock",
        "scene.ckpt",
        "scene",
    )


def test_selection_ignores_another_engines_model_and_unavailable_choices(
    client, settings, monkeypatch
):
    project, scene_id = _project_with_scene(client)
    project_id = project["id"]
    monkeypatch.setattr(model_manager, "recommend", _recommend_mock)
    client.put(
        f"/api/projects/{project_id}/generation-settings",
        json={
            "defaults": {"image_provider": "draw-things", "image_model": "project.ckpt"},
            "scenes": {scene_id: {"image_provider": "mock"}},
        },
    )

    picked = model_selection.resolve(
        settings, project_id, scene_id, "scene_image", available={"mock", "draw-things"}
    )
    assert (picked["provider"], picked["model"], picked["source"]) == (
        "mock",
        "",
        "scene",
    )

    client.put(
        f"/api/projects/{project_id}/generation-settings",
        json={"scenes": {}, "defaults": {"video_provider": "missing-engine"}},
    )
    picked = model_selection.resolve(
        settings, project_id, scene_id, "video_clip", available={"mock"}
    )
    assert (picked["provider"], picked["source"]) == ("mock", "recommended")


def _wait(client, job_id: str, timeout: float = 30.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        job = client.get(f"/api/jobs/{job_id}").json()
        if job["status"] in {"completed", "failed", "cancelled"}:
            return job
        time.sleep(0.05)
    raise AssertionError("job did not finish")


def test_scene_image_without_a_provider_uses_the_recommendation(
    client, monkeypatch
):
    project = client.post(
        "/api/projects",
        json={
            "title": "Defaults",
            "idea": "A short test scene.",
            "language": "en",
            "aspect_ratio": "9:16",
            "target_duration_sec": 10,
            "style": "cinematic",
            "audience": "",
        },
    ).json()
    started = client.post(
        f"/api/projects/{project['id']}/story/generate",
        json={"model": "mock", "scene_count": 1},
    )
    assert _wait(client, started.json()["job_id"])["status"] == "completed"
    document = client.get(f"/api/projects/{project['id']}/story").json()["document"]
    scene_id = document["scenes"][0]["id"]
    monkeypatch.setattr(model_manager, "recommend", _recommend_mock)

    response = client.post(
        f"/api/projects/{project['id']}/scenes/{scene_id}/image", json={}
    )
    assert response.status_code == 202, response.text
    job = _wait(client, response.json()["job_id"])
    assert job["status"] == "completed", job
    assert job["result"]["provider"] == "mock"


def test_benchmark_api_lists_recorded_runs(client, settings):
    init_db(settings)
    benchmark_service.record(settings, "mock", "image", width=1080, height=1920, duration_ms=1500)
    body = client.get("/api/models/benchmarks?model_id=mock&kind=image").json()
    assert body["count"] == 1
    assert body["benchmarks"][0]["duration_ms"] == 1500
    assert body["benchmarks"][0]["width"] == 1080
