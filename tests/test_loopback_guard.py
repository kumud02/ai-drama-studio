"""Foreign Host and Origin headers are rejected; the app itself is unaffected."""

from fastapi.testclient import TestClient


def test_loopback_host_and_origin_pass(client):
    assert client.get("/api/health").status_code == 200
    response = client.get("/api/health", headers={"Origin": "http://127.0.0.1"})
    assert response.status_code == 200


def test_localhost_is_an_allowed_origin(app):
    with TestClient(app, base_url="http://localhost:8000") as localhost:
        response = localhost.get(
            "/api/health", headers={"Origin": "http://localhost:8000"}
        )
    assert response.status_code == 200


def test_foreign_host_is_rejected(app):
    with TestClient(app, base_url="http://attacker.example") as rebound:
        response = rebound.get("/api/health")
    assert response.status_code == 403
    assert response.json() == {"detail": "Only loopback hosts are allowed"}


def test_foreign_origin_is_rejected(client):
    for origin in (
        "http://evil.example",
        "null",
        "http://127.0.0.1:9999",
        "https://127.0.0.1",
    ):
        response = client.get("/api/health", headers={"Origin": origin})
        assert response.status_code == 403, origin
        assert response.json() == {"detail": "Cross-origin requests are not allowed"}
