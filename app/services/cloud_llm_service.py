"""Cloud story providers: OpenAI (ChatGPT models) and Google Gemini.

Both use plain HTTPS with an API key from the environment. Keys are never
returned by the API, never written to the database, and never sent anywhere
except the provider's own endpoint.

Cost honesty:
- Ollama runs locally and is free.
- Gemini has a free API tier (rate limited) through Google AI Studio keys.
- The OpenAI API has no free tier; a ChatGPT subscription does not include API
  access. The UI states this rather than implying "free".
"""

from __future__ import annotations

import httpx

from ..config import Settings
from . import job_service

OPENAI_ID = "openai"
GEMINI_ID = "gemini"
PROVIDER_IDS = (OPENAI_ID, GEMINI_ID)

# Suggested models only: any model id the account can use may be typed in.
SUGGESTED_MODELS = {
    OPENAI_ID: ["gpt-4o-mini", "gpt-4o", "gpt-4.1-mini"],
    # Retired ids are not offered: 2.5-flash-lite now answers HTTP 404 for new
    # keys and points at the -latest alias, which is verified to work.
    GEMINI_ID: ["gemini-2.5-flash", "gemini-flash-lite-latest"],
}

KEY_ENV = {OPENAI_ID: "OPENAI_API_KEY", GEMINI_ID: "GEMINI_API_KEY"}


class CloudLLMError(RuntimeError):
    """A cloud story call failed. `.raw` keeps any partial body for debugging."""

    def __init__(self, message: str, raw: str = ""):
        super().__init__(message)
        self.raw = raw


def _key(settings: Settings, provider: str) -> str:
    if provider == OPENAI_ID:
        return settings.openai_api_key
    if provider == GEMINI_ID:
        return settings.gemini_api_key
    raise CloudLLMError(f"Unknown cloud provider: {provider}")


def _base_url(settings: Settings, provider: str) -> str:
    return (
        settings.openai_base_url if provider == OPENAI_ID else settings.gemini_base_url
    ).rstrip("/")


def default_model(settings: Settings, provider: str) -> str:
    if provider == OPENAI_ID:
        return settings.openai_model or SUGGESTED_MODELS[OPENAI_ID][0]
    return settings.gemini_model or SUGGESTED_MODELS[GEMINI_ID][0]


def providers(settings: Settings) -> list[dict]:
    """Story providers for the UI. Only key presence is reported, never the key."""
    return [
        {
            "id": OPENAI_ID,
            "name": "OpenAI API (ChatGPT models)",
            "available": bool(settings.openai_api_key),
            "mode": "cloud",
            "base_url": settings.openai_base_url,
            "key_env": KEY_ENV[OPENAI_ID],
            "key_present": bool(settings.openai_api_key),
            "models": SUGGESTED_MODELS[OPENAI_ID],
            "default_model": default_model(settings, OPENAI_ID),
            "pricing": "paid — the OpenAI API has no free tier; ChatGPT Plus does not include API access",
            "detail": (
                "API key found."
                if settings.openai_api_key
                else f"Set {KEY_ENV[OPENAI_ID]} in .env to enable OpenAI story generation."
            ),
        },
        {
            "id": GEMINI_ID,
            "name": "Google Gemini API",
            "available": bool(settings.gemini_api_key),
            "mode": "cloud",
            "base_url": settings.gemini_base_url,
            "key_env": KEY_ENV[GEMINI_ID],
            "key_present": bool(settings.gemini_api_key),
            "models": SUGGESTED_MODELS[GEMINI_ID],
            "default_model": default_model(settings, GEMINI_ID),
            "pricing": "free tier available — Google AI Studio keys include a rate-limited free tier",
            "detail": (
                "API key found."
                if settings.gemini_api_key
                else f"Set {KEY_ENV[GEMINI_ID]} in .env to enable Gemini story generation."
            ),
        },
    ]


def _error(status_code: int, body: str, provider: str) -> CloudLLMError:
    name = "OpenAI" if provider == OPENAI_ID else "Gemini"
    key_env = KEY_ENV[provider]
    snippet = (body or "").strip()[:300]
    if status_code in (401, 403):
        return CloudLLMError(
            f"{name} rejected the API key (HTTP {status_code}). Check {key_env} in .env."
        )
    if status_code == 429:
        extra = (
            " The Gemini free tier has daily and per-minute limits."
            if provider == GEMINI_ID
            else ""
        )
        return CloudLLMError(f"{name} rate limit or quota reached (HTTP 429).{extra}")
    if status_code == 404:
        return CloudLLMError(
            f"{name} does not know that model (HTTP 404). Pick another model for this account."
        )
    return CloudLLMError(f"{name} returned HTTP {status_code}: {snippet}")


# --------------------------------------------------------------------------- #
# Request bodies (pure functions so they can be tested without network)
# --------------------------------------------------------------------------- #

def openai_payload(model: str, prompt: str, temperature: float) -> dict:
    return {
        "model": model,
        "messages": [
            {
                "role": "system",
                "content": "You write short drama scripts. Reply with one JSON object only.",
            },
            {"role": "user", "content": prompt},
        ],
        "temperature": temperature,
        "response_format": {"type": "json_object"},
    }


def gemini_payload(prompt: str, temperature: float, disable_thinking: bool = True) -> dict:
    """A JSON-only story request.

    2.5 Flash spends thousands of thinking tokens from the same output budget;
    left on, a story can hit the cap and come back as truncated JSON. Disabling
    thinking for the JSON answer is cheaper, faster and complete. Pro models
    reject a zero budget, so the caller can ask for a plain payload instead.
    """
    config: dict = {
        "temperature": temperature,
        "responseMimeType": "application/json",
        "maxOutputTokens": 8192,
    }
    if disable_thinking:
        config["thinkingConfig"] = {"thinkingBudget": 0}
    return {
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": config,
    }


def openai_text(body: dict) -> str:
    choices = body.get("choices") or []
    if not choices:
        return ""
    return ((choices[0].get("message") or {}).get("content")) or ""


def gemini_text(body: dict) -> str:
    blocked = (body.get("promptFeedback") or {}).get("blockReason")
    if blocked:
        raise CloudLLMError(f"Gemini blocked the prompt ({blocked}). Try a different idea.")
    candidates = body.get("candidates") or []
    if not candidates:
        raise CloudLLMError("Gemini returned no candidates. Try again.")
    candidate = candidates[0]
    parts = ((candidate.get("content") or {}).get("parts")) or []
    # Thinking models can return reasoning parts; they are not the JSON answer.
    text = "".join(
        part.get("text", "") for part in parts if not part.get("thought")
    )
    finish = candidate.get("finishReason") or ""
    if finish == "MAX_TOKENS":
        raise CloudLLMError(
            "Gemini ran out of output tokens before it finished the story, so the "
            "JSON was cut off. Retry, or pick gemini-flash-lite-latest for a "
            "shorter answer.",
            raw=text,
        )
    if finish in ("SAFETY", "PROHIBITED_CONTENT", "BLOCKLIST", "SPII"):
        raise CloudLLMError(
            f"Gemini stopped the answer ({finish}). Try a different story idea.",
            raw=text,
        )
    if not text.strip():
        raise CloudLLMError(
            f"Gemini returned no text (finishReason {finish or 'missing'})."
            " Try again or pick another model."
        )
    return text


# --------------------------------------------------------------------------- #
# Calls
# --------------------------------------------------------------------------- #

def _post_openai(
    settings: Settings, model: str, prompt: str, temperature: float
) -> str:
    url = f"{_base_url(settings, OPENAI_ID)}/chat/completions"
    headers = {"Authorization": f"Bearer {_key(settings, OPENAI_ID)}"}
    payload = openai_payload(model, prompt, temperature)
    with httpx.Client(timeout=settings.cloud_timeout) as client:
        response = client.post(url, json=payload, headers=headers)
        if response.status_code == 400 and any(
            word in response.text.lower() for word in ("response_format", "temperature")
        ):
            # Reasoning models reject these fields; ask again without them.
            fallback = {
                "model": model,
                "messages": payload["messages"],
            }
            response = client.post(url, json=fallback, headers=headers)
    if response.status_code >= 400:
        raise _error(response.status_code, response.text, OPENAI_ID)
    return openai_text(response.json())


def _post_gemini(
    settings: Settings, model: str, prompt: str, temperature: float
) -> str:
    url = (
        f"{_base_url(settings, GEMINI_ID)}/models/{model}:generateContent"
        f"?key={_key(settings, GEMINI_ID)}"
    )
    with httpx.Client(timeout=settings.cloud_timeout) as client:
        response = client.post(url, json=gemini_payload(prompt, temperature))
        if response.status_code == 400:
            # Not every Gemini model accepts a disabled thinking budget (Pro
            # rejects it, flash-lite rejects it as an invalid argument). Retry
            # once with the plain JSON payload, which every model accepts.
            response = client.post(
                url, json=gemini_payload(prompt, temperature, disable_thinking=False)
            )
    if response.status_code >= 400:
        raise _error(response.status_code, response.text, GEMINI_ID)
    return gemini_text(response.json())


def generate(
    settings: Settings, provider: str, model: str, prompt: str, temperature: float
) -> str:
    if not _key(settings, provider):
        raise CloudLLMError(
            f"{provider} needs {KEY_ENV[provider]} in .env before it can generate stories."
        )
    job_service.check_cancel()
    try:
        if provider == OPENAI_ID:
            text = _post_openai(settings, model, prompt, temperature)
        else:
            text = _post_gemini(settings, model, prompt, temperature)
        if not text.strip():
            raise CloudLLMError(
                "The provider returned an empty response. Try again or pick another model."
            )
        # A cancel during the call still discards the answer.
        job_service.check_cancel()
        return text
    except httpx.ConnectError as exc:
        raise CloudLLMError(
            f"Cannot reach {'OpenAI' if provider == OPENAI_ID else 'Gemini'}. "
            "Check the network connection."
        ) from exc
    except httpx.TimeoutException as exc:
        raise CloudLLMError(
            "The cloud provider did not finish in time. Try a shorter story or retry."
        ) from exc


def test_provider(settings: Settings, provider: str, model: str = "") -> dict:
    """Cheap key check: list models instead of spending tokens on a generation."""
    if provider not in PROVIDER_IDS:
        return {"ok": False, "detail": f"Unknown provider: {provider}"}
    key = _key(settings, provider)
    if not key:
        return {
            "ok": False,
            "provider": provider,
            "detail": f"{KEY_ENV[provider]} is not set.",
        }
    base = _base_url(settings, provider)
    try:
        with httpx.Client(timeout=min(settings.cloud_timeout, 30.0)) as client:
            if provider == OPENAI_ID:
                response = client.get(
                    f"{base}/models", headers={"Authorization": f"Bearer {key}"}
                )
            else:
                response = client.get(f"{base}/models?key={key}")
        if response.status_code >= 400:
            error = _error(response.status_code, response.text, provider)
            return {"ok": False, "provider": provider, "detail": str(error)}
        entries = (response.json() or {}).get("data") or (response.json() or {}).get("models") or []
        return {
            "ok": True,
            "provider": provider,
            "model": model or default_model(settings, provider),
            "detail": f"Key works — {len(entries)} model(s) visible to this key.",
            "models": [
                entry.get("id") or entry.get("name", "").split("/")[-1]
                for entry in entries[:20]
            ],
        }
    except Exception as exc:  # noqa: BLE001 - reported to the UI
        if isinstance(exc, CloudLLMError):
            return {"ok": False, "provider": provider, "detail": str(exc)}
        return {
            "ok": False,
            "provider": provider,
            "detail": f"Could not reach the provider: {exc.__class__.__name__}",
        }
