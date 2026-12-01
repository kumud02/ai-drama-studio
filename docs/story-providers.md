# Story providers

Story Studio writes one JSON story document no matter which provider produces it.
All providers share `story_service.build_prompt`, `parse_story` and `normalize`, so
scene ids, character links and the JSON schema are identical everywhere.

| Provider | Adapter | Cost | Availability |
|---|---|---|---|
| `ollama` | `ollama_service` + `story_service._ollama_generate` | free, local | Installed models discovered at runtime |
| `gemini` | `cloud_llm_service` → `generativelanguage.googleapis.com` | free tier (rate limited) | `GEMINI_API_KEY` |
| `openai` | `cloud_llm_service` → `api.openai.com/v1` | paid (no free tier) | `OPENAI_API_KEY` |
| `mock` | fixed sample document | free | always |

Set keys in `.env` (copied from `.env.example`) and restart the app:

```bash
GEMINI_API_KEY=...        # https://aistudio.google.com/apikey — free tier
OPENAI_API_KEY=...        # https://platform.openai.com/api-keys — paid
OPENAI_MODEL=gpt-4o-mini
GEMINI_MODEL=gemini-2.5-flash
```

`OPENAI_BASE_URL` and `GEMINI_BASE_URL` exist so an OpenAI-compatible endpoint can be
used instead (Groq, OpenRouter, a local proxy). Nothing here claims those work; only the
two official URLs were used in this project.

## How a cloud call works

OpenAI (`POST /chat/completions`):

```json
{
  "model": "gpt-4o-mini",
  "messages": [
    {"role": "system", "content": "You write short drama scripts. Reply with one JSON object only."},
    {"role": "user", "content": "<story prompt>"}
  ],
  "temperature": 0.8,
  "response_format": {"type": "json_object"}
}
```

The key travels in the `Authorization: Bearer` header, never in the URL. If a reasoning
model rejects `response_format`/`temperature` with HTTP 400, the call is retried once
without those fields.

Gemini (`POST /models/{model}:generateContent?key=…`):

```json
{
  "contents": [{"role": "user", "parts": [{"text": "<story prompt>"}]}],
  "generationConfig": {"temperature": 0.8, "responseMimeType": "application/json"}
}
```

Gemini has no custom-header auth for this endpoint, so the key is a query parameter.
It is never logged by the app, and provider status responses only report
`key_present: true` — the value is never returned.

## Failure handling

| Situation | What the job shows |
|---|---|
| Missing key | `409` at request time: `… needs OPENAI_API_KEY in .env. Add the key and restart.` |
| 401 / 403 | `OpenAI rejected the API key (HTTP 401). Check OPENAI_API_KEY in .env.` |
| 429 | rate limit / quota message; for Gemini it names the free-tier limits |
| 404 | model not available to that key |
| Safety block (Gemini) | `Gemini blocked the prompt (SAFETY). Try a different idea.` |
| Unusable JSON | the same one-retry repair path Ollama already used |
| Network / timeout | unreachable or timed-out message; `ADS_CLOUD_TIMEOUT` (default 300 s) |

Failed calls save the raw response next to the story (`story/last-raw-response.txt`) like
Ollama does, and the job's error includes the reason.

## Endpoints

```bash
GET  /api/story/providers        # id, available, key_env, key_present, models, pricing, detail
POST /api/story/providers/test   # {"provider": "gemini", "model": "gemini-2.5-flash"}
```

The test endpoint lists models for cloud providers (cheap, no tokens) and performs the
one-word round trip for Ollama. The UI disables a cloud provider until its key exists, so
a missing key is visible before you press Generate.

## What was verified

- Provider discovery with and without keys (keys never echoed in the response).
- `409` for a cloud provider without a key, `422` for an unknown provider.
- OpenAI and Gemini request shapes via `httpx.MockTransport` (URL, auth placement,
  message/part content, `response_format`/`responseMimeType`, temperature).
- A full background job through the OpenAI adapter with a stubbed response: job
  completes, the story version records `provider: openai`, the document parses.
- The one-repair path when the first answer is not JSON.
- A provider failure surfaces on the job (`failed` + reason).
- Live: `GET /api/story/providers` on this Mac reports Ollama 0.40.19 available with its
  installed completion models, and OpenAI/Gemini disabled because no keys are set.

Verified live with a real Google AI Studio key: `gemini-2.5-flash` produced a 3-scene
story through a background job, and the story version recorded `provider: gemini`.
The first run exposed a prompt bug — the JSON shape example was hard-coded in Nepali,
so an English project came back in Nepali. `story_service.schema_example()` now builds
the example in the project's language (ne / en / hi) and the prompt says the values are
placeholders; a second run returned an English story (`Grandpa's Key`).

Also note: `gemini-2.0-flash` is retired for newly created keys. The default is
`gemini-2.5-flash` and the offered list is `gemini-2.5-flash`,
`gemini-2.5-flash-lite`.

Not verified: real OpenAI responses (the key's model list works, but no generation was
spent on it), and real Ollama story generation in this session (model load time); the
Ollama path itself is unchanged from the earlier verified milestone.
