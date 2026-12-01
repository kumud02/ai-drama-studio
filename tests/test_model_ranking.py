"""Ollama model ranking: the studio prefers instruct models that hold JSON."""

from app.services import ollama_service


def test_mid_size_instruct_models_outrank_tiny_ones():
    ranked = ollama_service.rank_models(
        ["gemma3:4b", "qwen2.5:14b-instruct", "llama3.1:8b", "qwen2.5:3b", "llava:13b"]
    )
    names = [item["name"] for item in ranked]

    assert names[0] == "qwen2.5:14b-instruct"
    assert names.index("llama3.1:8b") < names.index("qwen2.5:3b")
    top = ranked[0]
    assert top["family"] == "qwen2.5"
    assert top["recommended"] is True


def test_unknown_families_are_still_ranked_but_not_recommended():
    ranked = ollama_service.rank_models(["some-custom:latest"])
    assert ranked[0]["recommended"] is False
    assert ranked[0]["family"] == "other"


def test_recommended_model_uses_the_installed_list(monkeypatch):
    monkeypatch.setattr(
        ollama_service,
        "completion_models",
        lambda settings: [{"name": "llama3.1:8b"}, {"name": "qwen2.5:7b"}],
    )

    picked = ollama_service.recommended_model(None)

    assert picked["model"] == "qwen2.5:7b"
    assert "qwen2.5:7b" in picked["detail"]
    assert [item["name"] for item in picked["ranked"]][:2] == ["qwen2.5:7b", "llama3.1:8b"]


def test_no_models_installed_is_not_an_error(monkeypatch):
    monkeypatch.setattr(ollama_service, "completion_models", lambda settings: [])
    picked = ollama_service.recommended_model(None)
    assert picked["model"] == ""
    assert picked["ranked"] == []
