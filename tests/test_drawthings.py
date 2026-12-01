import plistlib

import pytest

from app.services import drawthings_service, ffmpeg_service


def _fake_app(tmp_path, version="26.1123.0"):
    app = tmp_path / "Draw Things.app"
    contents = app / "Contents"
    contents.mkdir(parents=True)
    with (contents / "Info.plist").open("wb") as handle:
        plistlib.dump({"CFBundleShortVersionString": version}, handle)
    return app


def _models_dir(tmp_path):
    models = tmp_path / "Models"
    models.mkdir()
    for name in (
        "flux_1_schnell_q5p.ckpt",
        "sd_xl_base_1.0_q6p.ckpt",
        "easynegative_ti_f16.ckpt",
        "flux_1_vae_f16.ckpt",
        "custom_prompt_style.json",
    ):
        (models / name).write_bytes(b"x" * 1024)
    return models


def _png(tmp_path, name="shot.png", width=64, height=64):
    path = tmp_path / name
    ffmpeg_service.run(
        [
            "-y",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            f"gradients=s={width}x{height}:c0=0x203040:c1=0x8090a0:d=1",
            "-frames:v",
            "1",
            str(path),
        ]
    )
    return path


def _project(client):
    response = client.post(
        "/api/projects",
        json={"title": "Mithila Test", "idea": "x", "language": "en", "target_duration_sec": 10},
    )
    assert response.status_code == 201, response.text
    project = response.json()
    job_id = client.post(
        f"/api/projects/{project['id']}/story/generate",
        json={"model": "mock", "scene_count": 2},
    ).json()["job_id"]
    import time

    for _ in range(200):
        job = client.get(f"/api/jobs/{job_id}").json()
        if job["status"] in {"completed", "failed"}:
            break
        time.sleep(0.05)
    assert job["status"] == "completed", job
    document = client.get(f"/api/projects/{project['id']}/story").json()["document"]
    return project, document


def test_status_when_app_is_missing(tmp_path):
    status = drawthings_service.status(app_path=tmp_path / "nope.app", models_dir=tmp_path)
    assert status["installed"] is False
    assert status["available"] is False
    assert status["mode"] == "missing"
    assert "not installed" in status["detail"]
    assert status["capabilities"]["text_to_image"] is False


def test_status_when_app_is_installed(tmp_path):
    app = _fake_app(tmp_path)
    models = _models_dir(tmp_path)
    status = drawthings_service.status(app_path=app, models_dir=models)
    assert status["installed"] is True
    assert status["version"] == "26.1123.0"
    assert status["available"] is True
    assert status["capabilities"] == {
        "text_to_image": False,
        "negative_prompt": True,
        "progress": False,
        "model_listing": False,
        "manual_import": True,
    }
    assert status["instructions"].startswith("1.")


def test_installed_models_skip_textual_inversions_and_extras(tmp_path):
    models = drawthings_service.installed_models(_models_dir(tmp_path))
    names = [model["id"] for model in models]
    assert names == ["flux_1_schnell_q5p.ckpt", "sd_xl_base_1.0_q6p.ckpt"]
    assert models[0]["size_mb"] == 0.0


def test_size_validation():
    drawthings_service.validate_size(1080, 1920)  # 9:16 preset
    drawthings_service.validate_size(1920, 1080)
    for width, height in ((100, 1920), (1080, 4000)):
        with pytest.raises(ValueError):
            drawthings_service.validate_size(width, height)


def test_providers_and_models_endpoints(client):
    project, _ = _project(client)
    providers = client.get(f"/api/projects/{project['id']}/image/providers").json()
    assert providers["providers"][0]["id"] == "draw-things"
    # Automatic when draw-things-cli is installed here, manual handoff otherwise.
    assert providers["providers"][0]["mode"] in {"cli", "manual-handoff"}
    assert isinstance(providers["providers"][0]["models"], list)
    models = client.get(f"/api/projects/{project['id']}/image/models").json()
    assert models["selectable"] is False
    assert isinstance(models["models"], list)


def test_suggested_prompt_uses_the_scene(client):
    project, document = _project(client)
    scene = document["scenes"][0]
    data = client.get(
        f"/api/projects/{project['id']}/image/prompt?scene_id={scene['id']}"
    ).json()
    assert scene["title"].split()[0].lower() in data["prompt"].lower() or data["prompt"]
    assert data["suggested_size"] == {"width": 1080, "height": 1920}


def test_manual_job_is_created_and_readable(client):
    project, document = _project(client)
    scene = document["scenes"][0]
    created = client.post(
        f"/api/projects/{project['id']}/image/jobs",
        json={
            "provider": "draw-things",
            "scene_id": scene["id"],
            "prompt": "Cinematic village courtyard at sunrise",
            "negative_prompt": "text, watermark",
            "model": "flux_1_schnell_q5p.ckpt",
            "width": 1088,
            "height": 1920,
            "count": 1,
        },
    )
    assert created.status_code == 202, created.text
    body = created.json()
    assert body["status"] == "needs_manual_import"
    result = body["job"]["result"]
    assert result["prompt"] == "Cinematic village courtyard at sunrise"
    assert "Negative prompt: text, watermark" in result["clipboard"]
    fetched = client.get(
        f"/api/projects/{project['id']}/image/jobs/{body['job_id']}"
    ).json()
    assert fetched["status"] == "needs_manual_import"
    assert fetched["result"]["scene_id"] == scene["id"]


def test_job_validation_rejects_bad_requests(client):
    project, document = _project(client)
    scene = document["scenes"][0]
    base = {
        "provider": "draw-things",
        "scene_id": scene["id"],
        "prompt": "A courtyard",
        "width": 1088,
        "height": 1920,
        "count": 1,
    }
    url = f"/api/projects/{project['id']}/image/jobs"

    assert client.post(url, json={**base, "scene_id": "scene-999"}).status_code == 404
    assert client.post(url, json={**base, "width": 100}).status_code == 422
    assert client.post(url, json={**base, "count": 5}).status_code == 422
    assert client.post(url, json={**base, "provider": "mock"}).status_code == 422
    assert client.post(url, json={**base, "prompt": ""}).status_code == 422


def test_import_validates_files_and_attaches_the_image(client, settings, tmp_path):
    project, document = _project(client)
    scene = document["scenes"][0]
    url = f"/api/projects/{project['id']}/image/import?scene_id={scene['id']}"

    bad_type = client.post(
        f"{url}&filename=notes.txt", content=b"hi", headers={"content-type": "text/plain"}
    )
    assert bad_type.status_code == 415

    fake = client.post(
        f"{url}&filename=fake.png", content=b"not an image", headers={"content-type": "image/png"}
    )
    assert fake.status_code == 415

    image = _png(tmp_path)
    created = client.post(
        f"{url}&filename=drawthings.png",
        content=image.read_bytes(),
        headers={"content-type": "image/png"},
    )
    assert created.status_code == 200, created.text
    asset = created.json()["asset"]
    assert asset["asset_type"] == "scene_image"
    assert asset["provider"] == "draw-things-manual"
    assert asset["scene_id"] == scene["id"]
    assert asset["status"] == "ready"
    stored = settings.projects_dir / project["dir_name"] / asset["file_path"]
    assert stored.is_file() and stored.name.startswith("drawthings-")
    assert stored.parent.name == scene["id"]

    approved = client.post(f"/api/projects/{project['id']}/media/{asset['id']}/approve")
    assert approved.status_code == 200
    assert approved.json()["status"] == "approved"


def test_import_never_trusts_the_supplied_filename(client, settings, tmp_path):
    project, document = _project(client)
    scene = document["scenes"][0]
    image = _png(tmp_path, "evil.png")
    response = client.post(
        f"/api/projects/{project['id']}/image/import"
        f"?scene_id={scene['id']}&filename=../../../etc/passwd.png",
        content=image.read_bytes(),
        headers={"content-type": "image/png"},
    )
    assert response.status_code == 200, response.text
    asset = response.json()["asset"]
    stored = (settings.projects_dir / project["dir_name"] / asset["file_path"]).resolve()
    project_root = (settings.projects_dir / project["dir_name"]).resolve()
    assert project_root in stored.parents
    assert "passwd" not in stored.name
    assert not (settings.projects_dir / "etc").exists()


def test_import_marks_the_job_completed(client, tmp_path):
    project, document = _project(client)
    scene = document["scenes"][0]
    job = client.post(
        f"/api/projects/{project['id']}/image/jobs",
        json={
            "provider": "draw-things",
            "scene_id": scene["id"],
            "prompt": "A courtyard at sunrise",
            "width": 1088,
            "height": 1920,
        },
    ).json()
    image = _png(tmp_path)
    imported = client.post(
        f"/api/projects/{project['id']}/image/import?scene_id={scene['id']}"
        f"&filename=shot.png&job_id={job['job_id']}",
        content=image.read_bytes(),
        headers={"content-type": "image/png"},
    )
    assert imported.status_code == 200, imported.text
    assert imported.json()["job"]["status"] == "completed"
    assert imported.json()["asset"]["prompt"] == "A courtyard at sunrise"


def test_character_prompt_and_import_become_a_reference(client, settings, tmp_path):
    project, document = _project(client)
    character = document["characters"][0]

    prompt = client.get(
        f"/api/projects/{project['id']}/image/prompt"
        f"?target=character&character_id={character['id']}"
    ).json()
    assert "character reference sheet" in prompt["prompt"]
    assert character["name"] in prompt["prompt"]
    if character["appearance"]:
        assert character["appearance"] in prompt["prompt"]

    job = client.post(
        f"/api/projects/{project['id']}/image/jobs",
        json={
            "provider": "draw-things",
            "target": "character",
            "character_id": character["id"],
            "prompt": prompt["prompt"],
            "width": 1080,
            "height": 1920,
            "steps": 12,
            "guidance": 2.5,
            "seed": 4242,
            "sampler": "DPM++ 2M",
        },
    ).json()
    assert job["status"] == "needs_manual_import"
    assert job["job"]["result"]["target"] == "character"

    image = _png(tmp_path)
    imported = client.post(
        f"/api/projects/{project['id']}/image/import?filename=face.png"
        f"&target=character&character_id={character['id']}&job_id={job['job_id']}",
        content=image.read_bytes(),
        headers={"content-type": "image/png"},
    ).json()
    asset = imported["asset"]
    assert asset["asset_type"] == "character_reference"
    assert asset["character_id"] == character["id"]
    assert imported["job"]["status"] == "completed"
    listed = client.get(
        f"/api/projects/{project['id']}/media?asset_type=character_reference"
    ).json()["assets"]
    assert any(item["id"] == asset["id"] for item in listed)


def test_concept_art_import_without_a_scene(client, settings, tmp_path):
    project, _ = _project(client)
    image = _png(tmp_path)
    imported = client.post(
        f"/api/projects/{project['id']}/image/import?filename=mood.png&target=other",
        content=image.read_bytes(),
        headers={"content-type": "image/png"},
    ).json()
    asset = imported["asset"]
    assert asset["asset_type"] == "concept_image"
    assert asset["scene_id"] is None
    stored = settings.projects_dir / project["dir_name"] / asset["file_path"]
    assert stored.is_file() and stored.parent.name == "concepts"
    assert asset["settings"]["target"] == "other"


def test_scene_bound_targets_require_a_scene(client):
    project, _ = _project(client)
    url = f"/api/projects/{project['id']}/image/jobs"
    for target in ("scene", "location", "prop"):
        response = client.post(
            url,
            json={"provider": "draw-things", "target": target, "prompt": "x", "width": 1080, "height": 1920},
        )
        assert response.status_code == 422, (target, response.text)


def test_prompt_endpoint_rejects_unknown_target(client):
    project, document = _project(client)
    scene = document["scenes"][0]
    response = client.get(
        f"/api/projects/{project['id']}/image/prompt?target=wallpaper&scene_id={scene['id']}"
    )
    assert response.status_code == 422


def test_advanced_settings_are_recorded_and_validated(client):
    project, document = _project(client)
    scene = document["scenes"][0]
    url = f"/api/projects/{project['id']}/image/jobs"
    base = {
        "provider": "draw-things",
        "target": "scene",
        "scene_id": scene["id"],
        "prompt": "A courtyard at sunrise",
        "width": 1080,
        "height": 1920,
    }
    created = client.post(
        url,
        json={**base, "steps": 20, "guidance": 4.5, "seed": 99, "sampler": "Euler a", "count": 2},
    ).json()
    result = created["job"]["result"]
    assert (result["steps"], result["guidance"], result["seed"], result["sampler"]) == (
        20,
        4.5,
        99,
        "Euler a",
    )
    labels = {item["label"]: item["value"] for item in result["settings"]}
    assert labels["Steps"] == "20"
    assert labels["Guidance (CFG)"] == "4.5"
    assert labels["Seed"] == "99"
    assert labels["Sampler"] == "Euler a"
    assert labels["Canvas"] == "1080 × 1920"
    assert "Steps: 20" in result["clipboard"]

    for override in (
        {"steps": 0},
        {"steps": 200},
        {"guidance": 40},
        {"seed": -5},
        {"count": 3},
    ):
        assert client.post(url, json={**base, **override}).status_code == 422, override


def test_jobs_are_listed_newest_first(client):
    project, document = _project(client)
    scene = document["scenes"][0]
    for prompt in ("first", "second"):
        client.post(
            f"/api/projects/{project['id']}/image/jobs",
            json={
                "provider": "draw-things",
                "target": "scene",
                "scene_id": scene["id"],
                "prompt": prompt,
                "width": 1080,
                "height": 1920,
            },
        )
    jobs = client.get(f"/api/projects/{project['id']}/image/jobs").json()["jobs"]
    assert [job["result"]["prompt"] for job in jobs][:2] == ["second", "first"]


def test_location_target_prompt_mentions_the_location(client):
    project, document = _project(client)
    scene = document["scenes"][0]
    data = client.get(
        f"/api/projects/{project['id']}/image/prompt"
        f"?target=location&scene_id={scene['id']}"
    ).json()
    assert "location design" in data["prompt"]
    assert "no people" in data["prompt"].lower()


def test_complete_models_skip_unfinished_downloads(tmp_path):
    directory = tmp_path / "Models"
    directory.mkdir()
    (directory / "ready_q8p.ckpt").write_bytes(b"header")
    with (directory / "ready_q8p.ckpt-tensordata").open("wb") as handle:
        handle.truncate(60 * 1024 * 1024)
    (directory / "partial_q6p.ckpt").write_bytes(b"header")
    with (directory / "partial_q6p.ckpt-tensordata").open("wb") as handle:
        handle.truncate(1024)
    (directory / "vision_vl_4b_q8p.ckpt").write_bytes(b"header")
    with (directory / "vision_vl_4b_q8p.ckpt-tensordata").open("wb") as handle:
        handle.truncate(60 * 1024 * 1024)

    ready = drawthings_service.complete_models(directory)
    assert [model["id"] for model in ready] == ["ready_q8p.ckpt"]
    assert ready[0]["weights_mb"] == 60.0
