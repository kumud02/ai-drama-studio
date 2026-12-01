"""Ollama adapter: connectivity, installed models.

Only the local HTTP API is used. No model names are hardcoded; whatever the
user has pulled is discovered at runtime.
"""

from __future__ import annotations

import httpx

from ..config import Settings


def _friendly_error(exc: Exception, base_url: str) -> str:
    if isinstance(exc, httpx.ConnectError):
        return (
            f"Cannot reach Ollama at {base_url}. Start the Ollama app "
            "(or run `ollama serve`) and try again."
        )
    if isinstance(exc, httpx.TimeoutException):
        return f"Ollama at {base_url} did not answer in time."
    if isinstance(exc, httpx.HTTPStatusError):
        return f"Ollama returned HTTP {exc.response.status_code}."
    return f"Ollama check failed: {exc.__class__.__name__}: {exc}"


# Families that reliably hold a long JSON screenplay in one answer. The studio's
# prompts are strict: a model that drops a quote or adds prose costs a retry.
PREFERRED_FAMILIES = (
    ("qwen2.5", 100),
    ("qwen3", 95),
    ("llama3.3", 90),
    ("gemma3", 85),
    ("mistral-nemo", 80),
    ("llama3.1", 75),
    ("phi4", 70),
    ("gemma2", 60),
    ("llama3", 55),
    ("mistral", 50),
    ("gemma4", 92),
    ("llama4", 88),
    ("deepseek", 70),
    # Version-agnostic fallbacks so a newer release of a good family is not
    # treated as unknown just because its tag is new.
    ("qwen", 60),
    ("gemma", 55),
    ("llama", 52),
)
_TINY_TAGS = (":0.5b", ":1b", ":1.5b", ":2b", ":3b")
_MID_TAGS = (":7b", ":8b", ":9b", ":12b", ":13b", ":14b", ":24b", ":27b", ":32b")


def rank_models(names: list[str]) -> list[dict]:
    """Order installed completion models by how well they write the schema.

    Pure ranking, no network: the UI can show which model it would pick and why.
    """
    scored: list[dict] = []
    for name in names:
        lowered = name.lower()
        base = lowered.split(":", 1)[0]
        score = 0
        family = ""
        for prefix, weight in PREFERRED_FAMILIES:
            if base.startswith(prefix) or lowered.startswith(prefix):
                score, family = weight, prefix
                break
        if any(tag in lowered for tag in _TINY_TAGS):
            # A 3B model cannot hold a 12-scene JSON script, however modern the
            # family: it loses to a mid-size model from an older family.
            score -= 25
        elif any(tag in lowered for tag in _MID_TAGS):
            score += 5
        if "instruct" in lowered:
            score += 3
        scored.append(
            {
                "name": name,
                "score": score,
                "family": family or "other",
                "recommended": bool(family),
            }
        )
    scored.sort(key=lambda item: (-item["score"], item["name"]))
    return scored


def recommended_model(settings: Settings) -> dict:
    """The best instruct model already pulled, with the ranking behind it."""
    names = [model["name"] for model in completion_models(settings)]
    ranked = rank_models(names)
    best = ranked[0] if ranked else None
    if best is None:
        return {"model": "", "ranked": [], "detail": "No completion model is installed in Ollama."}
    if best["recommended"]:
        detail = (
            f"{best['name']} writes the studio's JSON screenplay most reliably of "
            f"the {len(names)} installed model(s)."
        )
    else:
        detail = (
            f"No known instruct family is installed; {best['name']} is the best "
            "available. Pull a Qwen2.5/Llama 3.3/Gemma 3 model for stronger JSON."
        )
    return {"model": best["name"], "ranked": ranked[:10], "detail": detail}


def completion_models(settings: Settings) -> list[dict]:
    """Models that can write text (image-only models are excluded)."""
    info = status(settings)
    return [
        model
        for model in info.get("model_details", [])
        if "completion" in (model.get("capabilities") or [])
    ]


def test_model(settings: Settings, model: str) -> dict:
    """Tiny round-trip so the user can confirm a model answers before generating."""
    import time

    base_url = settings.ollama_base_url.rstrip("/")
    started = time.monotonic()
    try:
        with httpx.Client(timeout=min(settings.ollama_timeout, 120.0)) as client:
            response = client.post(
                f"{base_url}/api/generate",
                json={
                    "model": model,
                    "prompt": "Reply with the single word: OK",
                    "stream": False,
                    "options": {"num_predict": 8},
                },
            )
        if response.status_code == 404:
            return {"ok": False, "model": model, "detail": f"Model “{model}” is not installed."}
        response.raise_for_status()
        sample = (response.json().get("response") or "").strip()
        return {
            "ok": True,
            "model": model,
            "latency_ms": round((time.monotonic() - started) * 1000),
            "sample": sample[:80],
            "detail": f"Model answered in {round((time.monotonic() - started) * 1000)} ms",
        }
    except Exception as exc:  # noqa: BLE001 - reported to the UI
        return {"ok": False, "model": model, "detail": _friendly_error(exc, base_url)}


def status(settings: Settings) -> dict:
    """Return availability plus the installed model list."""
    base_url = settings.ollama_base_url.rstrip("/")
    info = {
        "id": "ollama",
        "name": "Ollama (story generation)",
        "available": False,
        "base_url": base_url,
        "version": None,
        "models": [],
        "model_details": [],
        "detail": "",
    }
    try:
        with httpx.Client(timeout=settings.health_timeout) as client:
            version = client.get(f"{base_url}/api/version")
            version.raise_for_status()
            tags = client.get(f"{base_url}/api/tags")
            tags.raise_for_status()
        entries = tags.json().get("models", [])
        details = [
            {
                "name": entry.get("name", ""),
                "size": entry.get("size"),
                "capabilities": entry.get("capabilities", []),
            }
            for entry in entries
            if entry.get("name")
        ]
        info.update(
            available=True,
            version=version.json().get("version"),
            models=[entry["name"] for entry in details],
            model_details=details,
            detail=f"{len(details)} model(s) installed",
        )
    except Exception as exc:  # noqa: BLE001 - reported to the UI, never raised
        info["detail"] = _friendly_error(exc, base_url)
    return info
