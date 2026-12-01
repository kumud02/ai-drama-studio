def test_health_reports_offline_ollama(client):
    response = client.get("/api/health")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["app"] == "AI Drama Studio"
    assert body["database"] == "ok"
    ollama = body["providers"]["ollama"]
    assert ollama["available"] is False
    assert "Ollama" in ollama["detail"]
    assert "ffmpeg" in body["providers"]


def test_providers_lists_expected_adapters(client):
    body = client.get("/api/providers").json()
    ids = [provider["id"] for provider in body["providers"]]
    assert ids == ["ollama", "ffmpeg"]
    assert all(provider["detail"] for provider in body["providers"])


def test_ollama_models_endpoint_when_offline(client):
    body = client.get("/api/models/ollama").json()
    assert body["available"] is False
    assert body["models"] == []
    assert body["base_url"].startswith("http://127.0.0.1:9")


def test_dashboard_page_and_static_assets(client):
    page = client.get("/")
    assert page.status_code == 200
    assert "AI Drama Studio" in page.text
    assert "tools-drawer" in page.text
    assert client.get("/static/css/style.css").status_code == 200
    assert client.get("/static/js/app.js").status_code == 200
    assert client.get("/static/js/tools.js").status_code == 200


def test_tools_lists_every_engine_with_system_stats(client):
    response = client.get("/api/tools")
    assert response.status_code == 200
    body = response.json()
    ids = {tool["id"] for tool in body["tools"]}
    assert {"ollama", "ffmpeg", "database", "voicestudio", "draw-things"} <= ids
    assert all({"id", "name", "group", "state", "hint", "actions"} <= set(tool) for tool in body["tools"])
    assert {"not_installed", "stopped"} <= set(body["counts"])
    unavailable = [
        tool for tool in body["tools"] if tool["state"] in {"not-installed", "stopped", "no-key"}
    ]
    assert all(tool["hint"] for tool in unavailable)
    system = body["system"]
    assert system["cpu"]["cores"] >= 1
    assert "percent" in system["cpu"]
    assert "percent" in system["memory"]
    assert system["state"] in {"low", "medium", "high"}
    assert body["counts"]["total"] == len(body["tools"])


def test_tool_action_rejects_unknown_tools(client):
    response = client.post("/api/tools/not-a-real-tool/start")
    assert response.status_code == 400
    assert "no start action" in response.json()["detail"]


def test_start_missing_only_runs_safe_stopped_tools(settings, monkeypatch):
    from app.services import tools_service

    tools = [
        {"id": "ready", "name": "Ready", "state": "ready", "actions": {"start": True, "stop": False}},
        {"id": "safe", "name": "Safe", "state": "stopped", "actions": {"start": True, "stop": False}},
        {"id": "not-installed", "name": "Not installed", "state": "not-installed", "actions": {"start": True, "stop": False}},
        {"id": "no-start", "name": "No start", "state": "stopped", "actions": {"start": False, "stop": False}},
    ]
    monkeypatch.setattr(tools_service, "snapshot", lambda *args, **kwargs: {"tools": tools})
    called = []
    monkeypatch.setattr(tools_service, "start_tool", lambda *args: called.append(args[1]))

    result = tools_service.start_missing(settings)

    assert called == ["safe"]
    assert result["results"]["started"] == [{"id": "safe", "name": "Safe"}]


def test_tool_state_separates_absent_from_stopped():
    from app.services import tools_service

    assert tools_service._state_for(False, installed=False) == "not-installed"
    assert tools_service._state_for(False, installed=True) == "stopped"


def test_stop_listener_reports_a_port_that_stays_open(monkeypatch):
    from app.services import tools_service

    monkeypatch.setattr(tools_service, "_run", lambda *args, **kwargs: None)
    monkeypatch.setattr(tools_service, "_port_open", lambda port: True)
    assert tools_service._stop_listener(8188) is False

    monkeypatch.setattr(tools_service, "_port_open", lambda port: False)
    assert tools_service._stop_listener(8188) is True
