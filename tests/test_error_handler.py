"""An unhandled exception returns the sanitised JSON 500 body."""

from fastapi.testclient import TestClient

from app.main import create_app


def test_unhandled_exception_returns_sanitised_json(settings):
    app = create_app(settings)

    @app.get("/api/_boom")
    def boom():
        raise RuntimeError("secret path /Users/someone/private.db")

    with TestClient(
        app, base_url="http://127.0.0.1", raise_server_exceptions=False
    ) as client:
        response = client.get("/api/_boom")

    assert response.status_code == 500
    assert response.headers["content-type"] == "application/json"
    assert response.json() == {"detail": "Internal server error"}
    assert "secret" not in response.text
    assert "private.db" not in response.text
