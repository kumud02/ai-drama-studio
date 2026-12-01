import uuid

from fastapi.testclient import TestClient

from app.main import create_app
from app.services.storage import PROJECT_SUBDIRS

PAYLOAD = {
    "title": "The Letter From My Village",
    "idea": "A young woman finds an old letter that changes how she sees her mother.",
    "language": "ne",
    "aspect_ratio": "9:16",
    "target_duration_sec": 60,
    "style": "cinematic animated drama",
    "audience": "family",
}


def _create(client, **overrides) -> dict:
    payload = {**PAYLOAD, **overrides}
    response = client.post("/api/projects", json=payload)
    assert response.status_code == 201, response.text
    return response.json()


def test_create_returns_project_and_creates_folders(client, settings):
    project = _create(client)
    assert str(uuid.UUID(project["id"])) == project["id"]
    assert project["stage"] == "DRAFT"
    assert project["archived"] is False
    assert project["title"] == PAYLOAD["title"]

    root = settings.projects_dir / project["dir_name"]
    assert root.is_dir()
    for sub in PROJECT_SUBDIRS:
        assert (root / sub).is_dir(), sub


def test_projects_survive_a_restart(client, settings):
    project = _create(client)

    # A fresh app instance on the same data directory == closing and reopening.
    with TestClient(create_app(settings), base_url="http://127.0.0.1") as restarted:
        listed = restarted.get("/api/projects").json()
    assert [item["id"] for item in listed] == [project["id"]]


def test_list_excludes_archived_by_default(client):
    active = _create(client, title="Active one")
    archived = _create(client, title="Archived one")
    client.patch(f"/api/projects/{archived['id']}", json={"archived": True})

    default_ids = [p["id"] for p in client.get("/api/projects").json()]
    all_ids = [p["id"] for p in client.get("/api/projects?include_archived=true").json()]
    assert default_ids == [active["id"]]
    assert set(all_ids) == {active["id"], archived["id"]}


def test_rename_keeps_folder_stable(client, settings):
    project = _create(client)
    response = client.patch(f"/api/projects/{project['id']}", json={"title": "A New Title"})
    assert response.status_code == 200
    updated = response.json()
    assert updated["title"] == "A New Title"
    assert updated["dir_name"] == project["dir_name"]
    assert (settings.projects_dir / project["dir_name"]).is_dir()


def test_update_stage_and_get_project(client):
    project = _create(client)
    response = client.patch(f"/api/projects/{project['id']}", json={"stage": "STORY_READY"})
    assert response.status_code == 200
    assert client.get(f"/api/projects/{project['id']}").json()["stage"] == "STORY_READY"

    bad = client.patch(f"/api/projects/{project['id']}", json={"stage": "NOT_A_STAGE"})
    assert bad.status_code == 422


def test_delete_moves_project_to_trash(client, settings):
    project = _create(client)
    folder = settings.projects_dir / project["dir_name"]
    assert folder.is_dir()

    response = client.delete(f"/api/projects/{project['id']}")
    assert response.status_code == 204
    assert not folder.exists()
    assert (settings.data_dir / "trash" / project["dir_name"]).is_dir()
    assert [row["id"] for row in client.get("/api/projects/trash").json()] == [project["id"]]
    assert project["id"] not in [row["id"] for row in client.get("/api/projects").json()]
    assert client.post(f"/api/projects/{project['id']}/restore").json()["restored_files"] is True
    assert folder.is_dir()


def test_validation_errors(client):
    assert client.post("/api/projects", json={**PAYLOAD, "title": "   "}).status_code == 422
    assert client.post("/api/projects", json={**PAYLOAD, "aspect_ratio": "4:3"}).status_code == 422
    assert client.post("/api/projects", json={**PAYLOAD, "language": "xx"}).status_code == 422
    assert client.post("/api/projects", json={**PAYLOAD, "target_duration_sec": 5}).status_code == 422


def test_unknown_and_malformed_ids_are_404(client):
    assert client.get(f"/api/projects/{uuid.uuid4()}").status_code == 404
    assert client.get("/api/projects/not-a-uuid").status_code == 404
    assert client.delete("/api/projects/..%2F..%2Fetc").status_code == 404


def test_devanagari_title_gets_a_safe_folder(client, settings):
    project = _create(client, title="गाउँको चिठ्ठी")
    folder_name = project["dir_name"]
    assert folder_name.startswith("project-")
    assert (settings.projects_dir / folder_name).is_dir()
