"""Duplicating projects, backing them up and measuring disk use."""

from __future__ import annotations

import io
import json
import time
import zipfile


def _project(client, title: str = "Admin Probe") -> dict:
    response = client.post(
        "/api/projects", json={"title": title, "idea": "A test of copies and backups."}
    )
    assert response.status_code == 201
    return response.json()


def _wait(client, job_id: str) -> dict:
    for _ in range(120):
        job = client.get(f"/api/jobs/{job_id}").json()
        if job["status"] in ("completed", "failed"):
            return job
        time.sleep(0.05)
    raise AssertionError("job did not finish")


def _story(client, project: dict) -> dict:
    response = client.post(
        f"/api/projects/{project['id']}/story/generate",
        json={"provider": "mock", "model": "mock", "scene_count": 2},
    )
    assert response.status_code == 202
    _wait(client, response.json()["job_id"])
    return client.get(f"/api/projects/{project['id']}/story").json()["document"]


def _image(client, project: dict, document: dict) -> dict:
    scene = document["scenes"][0]
    response = client.post(
        f"/api/projects/{project['id']}/scenes/{scene['id']}/image",
        json={"provider": "mock"},
    )
    assert response.status_code == 202
    assert _wait(client, response.json()["job_id"])["status"] == "completed"
    assets = client.get(
        f"/api/projects/{project['id']}/media?asset_type=scene_image"
    ).json()["assets"]
    assert assets
    return assets[0]


def _file(settings, project: dict, asset: dict):
    return settings.projects_dir / project["dir_name"] / asset["file_path"]


def test_duplicate_copies_work_into_an_independent_project(client, settings):
    project = _project(client)
    document = _story(client, project)
    asset = _image(client, project, document)
    original_file = _file(settings, project, asset)
    assert original_file.is_file()

    saved = client.put(
        f"/api/projects/{project['id']}/dialogue/settings",
        json={"pause_line_ms": 321, "chunk_chars": 90},
    )
    assert saved.status_code == 200

    response = client.post(f"/api/projects/{project['id']}/duplicate", json={})
    assert response.status_code == 201
    copy = response.json()
    assert copy["id"] != project["id"]
    assert copy["title"] == "Admin Probe (copy)"
    assert copy["dir_name"] != project["dir_name"]
    current = client.get(f"/api/projects/{project['id']}").json()
    assert copy["stage"] == current["stage"]

    copied_story = client.get(f"/api/projects/{copy['id']}/story").json()["document"]
    assert copied_story == document

    copied_assets = client.get(
        f"/api/projects/{copy['id']}/media?asset_type=scene_image"
    ).json()["assets"]
    assert len(copied_assets) == 1
    assert copied_assets[0]["id"] != asset["id"]
    copied_file = _file(settings, copy, copied_assets[0])
    assert copied_file.is_file()
    assert copied_file.read_bytes() == original_file.read_bytes()

    copied_settings = client.get(f"/api/projects/{copy['id']}/dialogue/settings").json()
    assert copied_settings["pause_line_ms"] == 321
    assert copied_settings["chunk_chars"] == 90

    # The source keeps its own rows and files.
    assert client.get(f"/api/projects/{project['id']}/media").json()["assets"]
    assert original_file.is_file()
    assert (
        client.get(f"/api/projects/{project['id']}/dialogue/settings").json()["chunk_chars"]
        == 90
    )


def test_backup_downloads_and_imports_as_a_new_project(client, settings):
    project = _project(client)
    document = _story(client, project)
    asset = _image(client, project, document)
    client.put(
        f"/api/projects/{project['id']}/dialogue/settings",
        json={"pause_line_ms": 275},
    )

    response = client.get(f"/api/projects/{project['id']}/backup")
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/zip"
    assert "attachment" in response.headers.get("content-disposition", "")
    archive = zipfile.ZipFile(io.BytesIO(response.content))
    names = archive.namelist()
    assert "manifest.json" in names
    assert f"files/{asset['file_path']}" in names
    manifest = json.loads(archive.read("manifest.json"))
    assert manifest["project"]["title"] == "Admin Probe"
    assert manifest["tables"]["media_assets"]

    imported = client.post(
        "/api/projects/import",
        content=response.content,
        headers={"Content-Type": "application/zip"},
    )
    assert imported.status_code == 201
    restored = imported.json()
    assert restored["id"] != project["id"]
    assert restored["title"] == "Admin Probe"
    assert restored["dir_name"] not in {project["dir_name"]}

    assert client.get(f"/api/projects/{restored['id']}/story").json()["document"] == document
    restored_assets = client.get(
        f"/api/projects/{restored['id']}/media?asset_type=scene_image"
    ).json()["assets"]
    assert len(restored_assets) == 1
    assert _file(settings, restored, restored_assets[0]).is_file()
    assert (
        client.get(f"/api/projects/{restored['id']}/dialogue/settings").json()[
            "pause_line_ms"
        ]
        == 275
    )

    # The same backup can be imported twice without id collisions.
    again = client.post("/api/projects/import", content=response.content)
    assert again.status_code == 201
    assert again.json()["id"] not in {project["id"], restored["id"]}


def test_import_rejects_non_backups_and_unsafe_paths(client, settings):
    assert client.post("/api/projects/import", content=b"not a zip").status_code == 400
    assert client.post("/api/projects/import", content=b"").status_code == 400

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(
            "manifest.json",
            json.dumps(
                {
                    "format": "ai-drama-studio-project",
                    "version": 1,
                    "project": {"title": "Escape Probe"},
                    "tables": {},
                }
            ),
        )
        archive.writestr("files/../escape.txt", "no")
    escaped = client.post("/api/projects/import", content=buffer.getvalue())
    assert escaped.status_code == 400
    assert not (settings.data_dir / "escape.txt").exists()
    assert not (settings.projects_dir.parent / "escape.txt").exists()
    assert not any(
        project["title"] == "Escape Probe" for project in client.get("/api/projects").json()
    )


def test_storage_report_measures_projects_and_trash(client):
    project = _project(client)
    document = _story(client, project)
    _image(client, project, document)

    report = client.get("/api/storage").json()
    entry = next(item for item in report["projects"] if item["id"] == project["id"])
    assert entry["bytes"] > 0
    assert entry["files"] >= 1
    assert entry["image_bytes"] > 0
    assert entry["missing"] is False
    assert report["projects_bytes"] >= entry["bytes"]
    assert report["free_bytes"] > 0
    assert report["database_bytes"] > 0
    assert report["trash"]["bytes"] == 0

    assert client.delete(f"/api/projects/{project['id']}").status_code == 204
    report = client.get("/api/storage").json()
    assert all(item["id"] != project["id"] for item in report["projects"])
    assert report["trash"]["bytes"] > 0
    assert [item["dir_name"] for item in report["trash"]["projects"]] == [project["dir_name"]]
    assert report["trash"]["projects"][0]["bytes"] > 0
