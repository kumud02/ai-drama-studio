"""Nepali story generation through the local Ollama HTTP API.

Design notes:
- Only local HTTP is used; nothing is sent anywhere else.
- The model is chosen by the user; no model name is hardcoded.
- Output is requested as JSON and validated. If validation fails, the raw
  response is kept for debugging and one repair attempt is made.
- A `mock` provider produces a fixed Nepali story so the app and tests work
  without loading a model.
"""

from __future__ import annotations

import json
import re
import shutil
import threading
import time
from dataclasses import dataclass
from pathlib import Path

import httpx
from pydantic import ValidationError

from ..config import Settings
from ..database import get_db, utcnow
from ..models.project import LANGUAGES, Project
from ..models.story import DialogueLine, Scene, StoryCharacter, StoryDocument
from . import ai_log_service, cloud_llm_service, job_service, ollama_service, storage

MOCK_MODEL = "mock"
STORY_SCHEMA_VERSION = 1


class StoryGenerationError(RuntimeError):
    """Generation failed; `.raw` may contain the model output for debugging."""

    def __init__(self, message: str, raw: str = ""):
        super().__init__(message)
        self.raw = raw


class RepeatLoopError(StoryGenerationError):
    """Ollama's repeat guard aborted a prediction that kept repeating tokens.

    Not a token/context limit and not a quota: the model degenerated into a loop.
    """


@dataclass
class GeneratedStory:
    document: StoryDocument
    raw: str
    prompt: str
    provider: str
    model: str


# --------------------------------------------------------------------------- #
# Prompt
# --------------------------------------------------------------------------- #

_SCHEMA_SAMPLES = {
    "ne": {
        "title": "कथाको शीर्षक",
        "language": "ne",
        "logline": "एक वाक्यमा कथाको सार",
        "synopsis": "कथाको छोटो सारांश",
        "characters": [
            {
                "id": "character-1",
                "name": "मुख्य पात्र",
                "role": "मुख्य भूमिका",
                "age": "उमेर",
                "gender": "लिंग",
                "appearance": "late 20s, short black hair (English)",
                "clothing": "blue denim jacket, white t-shirt (English)",
                "personality": "स्वभाव",
                "background": "पृष्ठभूमि",
                "motivation": "के चाहन्छ",
                "relationships": "सम्बन्ध",
                "speech_style": "बोल्ने शैली",
                "voice_notes": "आवाजको नोट",
            }
        ],
        "scenes": [
            {
                "id": "scene-001",
                "title": "दृश्य १",
                "location": "स्थान",
                "time": "समय",
                "characters": ["character-1"],
                "action": "दृश्यमा हुने गतिविधि",
                "emotion": "भावना",
                "dialogue": [
                    {"character_id": "character-1", "text": "संवाद", "emotion": "warm"}
                ],
                "narration": "",
                "visual_prompt": "Detailed visual prompt in English",
            }
        ],
    },
    "en": {
        "title": "Story title",
        "language": "en",
        "logline": "The story in one sentence",
        "synopsis": "A short synopsis",
        "characters": [
            {
                "id": "character-1",
                "name": "Main character",
                "role": "lead",
                "age": "age",
                "gender": "gender",
                "appearance": "what they look like",
                "clothing": "what they wear",
                "personality": "how they behave",
                "background": "where they come from",
                "motivation": "what they want",
                "relationships": "who they know",
                "speech_style": "how they speak",
                "voice_notes": "voice direction",
            }
        ],
        "scenes": [
            {
                "id": "scene-001",
                "title": "Scene 1",
                "location": "place",
                "time": "time of day",
                "characters": ["character-1"],
                "action": "what happens on screen",
                "emotion": "the feeling",
                "dialogue": [
                    {"character_id": "character-1", "text": "Spoken line", "emotion": "warm"}
                ],
                "narration": "",
                "visual_prompt": "Detailed visual prompt in English",
            }
        ],
    },
    "hi": {
        "title": "कहानी का शीर्षक",
        "language": "hi",
        "logline": "एक वाक्य में कहानी",
        "synopsis": "कहानी का छोटा सारांश",
        "characters": [
            {
                "id": "character-1",
                "name": "मुख्य पात्र",
                "role": "मुख्य भूमिका",
                "age": "उम्र",
                "gender": "लिंग",
                "appearance": "दिखने की विशेषताएँ",
                "clothing": "कपड़े",
                "personality": "स्वभाव",
                "background": "पृष्ठभूमि",
                "motivation": "क्या चाहता है",
                "relationships": "रिश्ते",
                "speech_style": "बोलने का तरीका",
                "voice_notes": "आवाज़ का नोट",
            }
        ],
        "scenes": [
            {
                "id": "scene-001",
                "title": "दृश्य 1",
                "location": "स्थान",
                "time": "समय",
                "characters": ["character-1"],
                "action": "दृश्य में क्या होता है",
                "emotion": "भावना",
                "dialogue": [
                    {"character_id": "character-1", "text": "संवाद", "emotion": "warm"}
                ],
                "narration": "",
                "visual_prompt": "Detailed visual prompt in English",
            }
        ],
    },
}


def schema_example(language: str) -> str:
    """JSON shape example in the project's language.

    The sample values decide the output language in practice: a hard-coded
    Nepali sample made English projects come back in Nepali.
    """
    sample = _SCHEMA_SAMPLES.get(language) or _SCHEMA_SAMPLES["en"]
    return json.dumps(sample, ensure_ascii=False, indent=2)


# The local clip engine animates about five seconds per scene. A long film is
# more scenes, not longer ones: stretching a 5 s take to 10 s plays in slow
# motion, which reads as broken rather than cinematic.
SCENE_SECONDS = 5
MIN_SCENES = 4
MAX_SCENES = 16


def scene_count(target_duration_sec: int) -> int:
    """One ~5-second scene per beat: a 60-second story is 12 scenes."""
    return max(
        MIN_SCENES, min(MAX_SCENES, round(target_duration_sec / SCENE_SECONDS))
    )


_PROFILE_FIELDS = (
    ("Age", "age"),
    ("Gender", "gender"),
    ("Appearance", "appearance"),
    ("Clothing", "clothing"),
    ("Personality", "personality"),
    ("Background", "background"),
    ("Motivation", "motivation"),
    ("Relationships", "relationships"),
    ("Speech style", "speech_style"),
    ("Voice notes", "voice_notes"),
)


def character_bible(characters: list[StoryCharacter]) -> str:
    """Compact, prompt-ready canon for the current cast."""
    if not characters:
        return "- (no character profiles yet)"
    lines: list[str] = []
    for character in characters:
        name = character.name or "Unnamed"
        role = character.role or "role not set"
        lines.append(f"- {character.id} · {name} — {role}")
        for label, attribute in _PROFILE_FIELDS:
            value = (getattr(character, attribute) or "").strip()
            if value:
                lines.append(f"  {label}: {value}")
    return "\n".join(lines)


# Rules that make Nepali dialogue sound like speech when the TTS engine reads it.
# Kept together so they can be tuned without touching the prompt body.
_NEPALI_DIALOGUE_RULES = (
    "- Spoken dialogue is everyday conversational Nepali that a real person would say\n"
    "  in this situation: not literary, news-style, textbook or translated from English.\n"
    "- Dialogue stays in Devanagari with no English words, narration or stage directions.\n"
    "- Match the delivery to the line's emotion: anger is short and direct, nerves may\n"
    "  stumble or trail off, sadness stays simple and restrained, comedy sets up one\n"
    "  clear punchline instead of making every line a joke.\n"
    "- Keep each line short enough to say in one breath; punctuation marks the pause\n"
    "  the actor would take.\n"
    "- Write every line already in its final spoken form: the words an actor says aloud\n"
    "  in this scene, not a written sentence that would need converting later."
)


def _dialogue_rules(project: Project) -> str:
    return _NEPALI_DIALOGUE_RULES + "\n" if project.language == "ne" else ""


def build_prompt(
    project: Project,
    scenes: int | None = None,
    characters: list[StoryCharacter] | None = None,
) -> str:
    language_name = LANGUAGES.get(project.language, "Nepali")
    scene_total = scenes or scene_count(project.target_duration_sec)
    idea = project.idea or project.title
    audience = project.audience or "general audience"
    if project.language == "ne":
        setting_rule = (
            "- Nepali names, places and social context that fit the idea; keep every "
            "character consistent."
        )
    else:
        setting_rule = (
            f"- Names, places and social context that fit the idea and suit {language_name}; "
            "keep every character consistent."
        )
    cast = ""
    dialogue_rules = _dialogue_rules(project)
    if characters:
        cast = f"""
Existing cast (canon — keep these exact ids and names, and do not contradict their profiles):
{character_bible(characters)}
"""
    return f"""You are an experienced {language_name} short-drama screenwriter.

Write an original short drama for a {project.target_duration_sec}-second \
{project.aspect_ratio} short video. Everything the viewer hears must be in \
{language_name}; when the language is Nepali, write in Devanagari and use natural \
spoken Nepali without mixing English into dialogue.

Story idea: {idea}
Audience and tone: {audience}
Visual style: {project.style}
{cast}
Requirements:
- Exactly {scene_total} scenes that form a clear beginning, conflict, turning point and resolution.
{setting_rule}
- Emotionally engaging, simple language a phone viewer can follow.
- Character ids must look like "character-1", scene ids like "scene-001".
- "characters" in a scene lists only character ids that appear in that scene.
- Every character's "age" and "gender" must also be short ENGLISH phrases (an image
  model cannot read {language_name}); describe what a camera sees: age, gender, build,
  complexion, hair, clothing and distinguishing features.
- Fill every character profile field: age, gender, background, motivation, relationships \
and speech_style. Make every line of dialogue fit that speaker's profile.
- "visual_prompt" must be a detailed ENGLISH prompt for an image model: who is in frame, \
action, location, time of day, lighting, camera framing, mood, and the character's \
clothing/appearance so images stay consistent between scenes.
- Every character's "appearance" and "clothing" must also be short ENGLISH phrases \
(an image model cannot read {language_name}), while all other values stay in \
{language_name}.
- "narration" is optional; leave it "" when dialogue carries the scene.
- Every dialogue line needs an "emotion" from this fixed list: neutral, warm, sad,
  happy, surprised, questioning, tense, whisper. It is passed to the TTS engine,
  so pick the one the line is acted with. The scene's "emotion" stays a short phrase
  describing the mood; it is mapped onto the same list for narration.
{dialogue_rules}- Name every on-screen character inside "visual_prompt" and restate that character's
  age, gender, appearance and clothing from the profile, so each scene shows the same
  person instead of a new stranger.

Write every text value (title, logline, synopsis, names, scene titles, locations,
action, emotion, dialogue, narration) in {language_name}, and set "language" to
"{project.language}". The JSON below shows only the SHAPE and key names; its values are
placeholders that must be replaced, not copied.

Return ONLY one JSON object with exactly these keys, and no other text:
{schema_example(project.language)}
"""


# --------------------------------------------------------------------------- #
# Parsing and normalising
# --------------------------------------------------------------------------- #

_FENCE = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL)


def _extract_json(text: str) -> dict:
    """Pull the first JSON object out of a model answer."""
    if not text or not text.strip():
        raise ValueError("The model returned an empty response.")

    candidates = [match.group(1) for match in _FENCE.finditer(text)]
    candidates.append(text)

    for candidate in candidates:
        candidate = candidate.strip()
        start, end = candidate.find("{"), candidate.rfind("}")
        if start == -1 or end <= start:
            continue
        try:
            parsed = json.loads(candidate[start : end + 1], strict=False)
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, dict):
            return parsed
    raise ValueError("No JSON object found in the model response.")


def _unique(base: str, used: set[str]) -> str:
    candidate = base
    index = 2
    while candidate in used:
        candidate = f"{base}-{index}"
        index += 1
    used.add(candidate)
    return candidate


def normalize(document: StoryDocument) -> StoryDocument:
    """Repair ids, link scene characters by id or name, and renumber scenes."""
    used_char_ids: set[str] = set()
    name_to_id: dict[str, str] = {}
    from .media_service import clean_prompt

    characters: list[StoryCharacter] = []

    for index, character in enumerate(document.characters, start=1):
        char_id = character.id or f"character-{index}"
        char_id = _unique(char_id, used_char_ids)
        character = character.model_copy(update={"id": char_id})
        characters.append(character)
        if character.name:
            name_to_id.setdefault(character.name.lower(), char_id)

    scenes: list[Scene] = []
    for index, scene in enumerate(document.scenes, start=1):
        scene_id = scene.id or f"scene-{index:03d}"
        linked: list[str] = []
        for entry in scene.characters:
            key = entry.strip().lower()
            linked_id = entry if entry in used_char_ids else name_to_id.get(key, "")
            if linked_id and linked_id not in linked:
                linked.append(linked_id)

        dialogue = [
            DialogueLine(
                character_id=(
                    line.character_id
                    if line.character_id in used_char_ids
                    else name_to_id.get(line.character_id.strip().lower(), "")
                ),
                text=line.text,
            )
            for line in scene.dialogue
            if line.text
        ]

        scenes.append(
            scene.model_copy(
                update={
                    "id": scene_id,
                    "characters": linked,
                    "dialogue": dialogue,
                    "visual_prompt": clean_prompt(scene.visual_prompt)
                    if scene.visual_prompt
                    else scene.visual_prompt,
                    "title": scene.title or f"दृश्य {index}",
                }
            )
        )

    return document.model_copy(update={"characters": characters, "scenes": scenes})


def parse_story(raw: str, language: str = "ne") -> StoryDocument:
    data = _extract_json(raw)
    data.setdefault("language", language)
    if not data.get("scenes"):
        raise ValueError("The model response has no scenes.")
    document = StoryDocument.model_validate(data)
    return normalize(document)


# --------------------------------------------------------------------------- #
# Ollama
# --------------------------------------------------------------------------- #

def _sampling_options(temperature: float, attempt: int) -> dict:
    """Sampling settings for a story request.

    The first attempt uses the requested temperature. If Ollama aborts the
    first attempt for repeating tokens, the retry penalises repeats harder,
    widens the penalty window, shortens the output and adds some randomness —
    all of which break degenerate loops without changing the prompt.
    """
    if attempt <= 1:
        return {"temperature": temperature, "num_predict": 4096}
    return {
        "temperature": round(min(1.3, temperature + 0.25), 2),
        "repeat_penalty": 1.3,
        "repeat_last_n": 1024,
        "num_predict": 3072,
    }


def _response_error(response: httpx.Response) -> StoryGenerationError:
    """Map an Ollama HTTP error to a clear, typed exception."""
    body = (response.text or "").strip()
    lowered = body.lower()
    if "repeat limit" in lowered or "prediction aborted" in lowered:
        return RepeatLoopError(
            "The model kept repeating itself, so Ollama stopped the output. "
            "Retrying once with adjusted sampling.",
            raw=body,
        )
    return StoryGenerationError(f"Ollama returned HTTP {response.status_code}: {body[:300]}")


def _ollama_generate(
    settings: Settings, model: str, prompt: str, temperature: float, attempt: int = 1
) -> str:
    """One Ollama call, run on a helper thread so Cancel never waits for it.

    A wedged local runner blocks in a socket read, and macOS does not wake that
    read when another thread closes the socket. Waiting for it would make
    Cancel and Reset the only way out; this way the job stops on the next
    0.2 s tick, and the request is abandoned (it still stops itself when the
    stream ends or times out).
    """
    job_id = job_service.current_job_id()
    outcome: dict[str, object] = {}
    finished = threading.Event()

    def run() -> None:
        try:
            outcome["text"] = _ollama_stream(
                settings, model, prompt, temperature, attempt, job_id
            )
        except BaseException as exc:  # noqa: BLE001 - re-raised on the job thread
            outcome["error"] = exc
        finally:
            finished.set()

    threading.Thread(target=run, name="ollama-generate", daemon=True).start()
    while not finished.wait(0.2):
        job_service.check_cancel()
    error = outcome.get("error")
    if error is not None:
        raise error
    return str(outcome.get("text") or "")


def _ollama_stream(
    settings: Settings,
    model: str,
    prompt: str,
    temperature: float,
    attempt: int,
    job_id: str | None,
) -> str:
    """Stream one story, stopping at a cancel between chunks."""
    base_url = settings.ollama_base_url.rstrip("/")
    payload = {
        "model": model,
        "prompt": prompt,
        "stream": True,
        "format": "json",
        "options": _sampling_options(temperature, attempt),
    }
    try:
        with httpx.Client(timeout=settings.ollama_timeout) as client:
            with client.stream(
                "POST", f"{base_url}/api/generate", json=payload
            ) as response:
                # Closing the response drops the socket, which is the only thing
                # that stops a runner wedged before its first token (closing the
                # client alone leaves an in-flight stream open).
                job_service.register_abort(response.close, job_id)
                try:
                    if response.status_code == 404:
                        raise StoryGenerationError(
                            f"Model “{model}” is not installed in Ollama. "
                            "Pull it in Ollama, or pick another model."
                        )
                    if response.status_code >= 400:
                        body = response.read().decode("utf-8", "replace")
                        raise _response_error(
                            httpx.Response(response.status_code, text=body)
                        )
                    pieces: list[str] = []
                    stats: dict = {}
                    last_note = 0.0
                    job_service.set_progress(
                        settings, "waiting for the first token", job_id=job_id
                    )
                    for line in response.iter_lines():
                        job_service.check_cancel(job_id)
                        if not line.strip():
                            continue
                        chunk = json.loads(line)
                        if chunk.get("error"):
                            raise StoryGenerationError(
                                "Ollama returned an error: " + str(chunk["error"])[:300]
                            )
                        pieces.append(chunk.get("response") or "")
                        if chunk.get("done"):
                            stats = chunk
                        now = time.monotonic()
                        if now - last_note >= 1.0:
                            last_note = now
                            job_service.set_progress(
                                settings,
                                f"{len(''.join(pieces).split()):,} words written",
                                job_id=job_id,
                            )
                    text = "".join(pieces)
                    if not text.strip():
                        reason = stats.get("done_reason") or "unknown"
                        produced = stats.get("eval_count") or 0
                        raise StoryGenerationError(
                            "Ollama finished without returning any text "
                            f"(done_reason: {reason}, {produced} tokens generated). "
                            "A thinking model such as qwen3.5 can spend its whole "
                            "output budget thinking instead of answering. Pick "
                            "gemma3:4b or a cloud model.",
                            raw=text,
                        )
                    return text
                finally:
                    job_service.unregister_abort(response.close, job_id)
    except httpx.ConnectError as exc:
        raise StoryGenerationError(
            f"Cannot reach Ollama at {base_url}. Start the Ollama app and try again."
        ) from exc
    except httpx.TimeoutException as exc:
        raise StoryGenerationError(
            "Ollama did not finish in time. Try a smaller model or a shorter story "
            "(ADS_OLLAMA_TIMEOUT in .env raises the limit)."
        ) from exc
    except httpx.HTTPError as exc:
        # A cancel closes the socket mid-stream; that is a cancel, not a failure.
        job_service.check_cancel(job_id)
        raise StoryGenerationError(f"Ollama connection failed: {exc}") from exc


def local_text(
    settings: Settings, model: str, prompt: str, temperature: float = 0.4
) -> str:
    """One local Ollama completion, for small JSON answers (dialogue review)."""
    return _generate_with_retry(settings, model, prompt, temperature)


def _generate_with_retry(
    settings: Settings, model: str, prompt: str, temperature: float
) -> str:
    """One free retry when Ollama aborts for repeated tokens."""
    try:
        return _ollama_generate(settings, model, prompt, temperature, attempt=1)
    except RepeatLoopError:
        pass  # fall through to the adjusted-sampling retry

    try:
        return _ollama_generate(settings, model, prompt, temperature, attempt=2)
    except RepeatLoopError as exc:
        raise StoryGenerationError(
            "The model kept repeating itself and Ollama aborted the output twice, even "
            "after a retry with adjusted sampling. A small model often cannot hold a "
            "full Nepali story in JSON. Try a larger model (for example gemma4:12b), "
            "a shorter target duration, or regenerate.",
            raw=exc.raw,
        ) from exc


def _parse_with_repair(
    settings: Settings,
    project: Project,
    prompt: str,
    temperature: float,
    raw: str,
    retry,
) -> tuple[StoryDocument, str]:
    """Parse a model answer; if it is unusable, ask once more with the error."""
    try:
        return parse_story(raw, project.language), raw
    except (ValueError, ValidationError) as first_error:
        try:
            repaired = retry(
                _repair_prompt(prompt, raw, str(first_error)),
                min(1.1, temperature + 0.1),
            )
            return parse_story(repaired, project.language), repaired
        except (ValueError, ValidationError) as second_error:
            raise StoryGenerationError(
                "The model did not return a usable story structure. "
                "The raw output was saved for inspection — try again or pick another model. "
                f"({second_error})",
                raw=raw,
            ) from second_error


def _cloud_generate(
    settings: Settings, provider: str, model: str, prompt: str, temperature: float
) -> str:
    try:
        return cloud_llm_service.generate(settings, provider, model, prompt, temperature)
    except cloud_llm_service.CloudLLMError as exc:
        raise StoryGenerationError(str(exc), raw=exc.raw) from exc


def _repair_prompt(original_prompt: str, raw: str, error: str) -> str:
    return f"""{original_prompt}

Your previous answer could not be read as a valid JSON object.
Problem: {error}

Previous answer:
{raw[:4000]}

Return the corrected answer as one JSON object only, following the schema exactly."""


def story_provider_summary(settings: Settings) -> list[dict]:
    """Every text engine this machine can use, for the flow capabilities view."""
    info = ollama_service.status(settings)
    models = [
        model["name"]
        for model in info.get("model_details", [])
        if "completion" in (model.get("capabilities") or [])
    ]
    return [
        {
            "id": "ollama",
            "name": "Ollama (local, free)",
            "available": info["available"],
            "models": models,
            "detail": info["detail"],
        },
        *[
            {
                "id": provider["id"],
                "name": provider["name"],
                "available": provider["available"],
                "models": provider["models"],
                "detail": provider["detail"],
            }
            for provider in cloud_llm_service.providers(settings)
        ],
        {
            "id": "mock",
            "name": "Mock story",
            "available": True,
            "models": ["mock"],
            "detail": "Fixed sample story; no model or key needed.",
        },
    ]


def generate_story(
    settings: Settings,
    project: Project,
    model: str,
    temperature: float = 0.8,
    scenes: int | None = None,
    provider: str = "ollama",
    characters: list[StoryCharacter] | None = None,
) -> GeneratedStory:
    """Generate a story with the mock, local Ollama or a cloud provider."""
    prompt = build_prompt(project, scenes, characters)
    started = time.monotonic()

    def log_call(provider_id: str, model_id: str, raw_text: str, error: str = "") -> None:
        ai_log_service.record(
            settings,
            project_id=project.id,
            kind="story",
            provider=provider_id,
            model=model_id,
            request=prompt,
            response=raw_text,
            error=error,
            duration_ms=int((time.monotonic() - started) * 1000),
        )

    if provider == "mock" or model == MOCK_MODEL:
        document = parse_story(
            json.dumps(_mock_document(project), ensure_ascii=False, indent=2), project.language
        )
        if scenes and scenes < len(document.scenes):
            document = document.model_copy(update={"scenes": document.scenes[:scenes]})
        raw = document.model_dump_json(indent=2)
        return GeneratedStory(document, raw, prompt, "mock", MOCK_MODEL)

    if provider in cloud_llm_service.PROVIDER_IDS:
        job_service.set_progress(settings, "one provider request in flight")
        try:
            raw = _cloud_generate(settings, provider, model, prompt, temperature)
            document, raw = _parse_with_repair(
                settings,
                project,
                prompt,
                temperature,
                raw,
                lambda text, temp: _cloud_generate(settings, provider, model, text, temp),
            )
        except job_service.JobCancelled:
            raise
        except Exception as exc:  # log what the provider said, then surface the error
            # Keep the provider's own output (even a truncated one) so the
            # console can show what actually came back.
            log_call(provider, model, getattr(exc, "raw", "") or "", str(exc))
            raise
        log_call(provider, model, raw)
        return GeneratedStory(document, raw, prompt, provider, model)

    try:
        raw = _generate_with_retry(settings, model, prompt, temperature)
        document, raw = _parse_with_repair(
            settings,
            project,
            prompt,
            temperature,
            raw,
            lambda text, temp: _generate_with_retry(settings, model, text, temp),
        )
    except job_service.JobCancelled:
        raise
    except Exception as exc:
        log_call("ollama", model, "", str(exc))
        raise
    log_call("ollama", model, raw)
    return GeneratedStory(document, raw, prompt, "ollama", model)


# --------------------------------------------------------------------------- #
# Mock provider
# --------------------------------------------------------------------------- #

def build_rewrite_prompt(
    project: Project,
    document: StoryDocument,
    scene_ids: list[str],
    instruction: str = "",
) -> str:
    """Prompt that improves only the named scenes and keeps the rest verbatim."""
    language_name = LANGUAGES.get(project.language, "Nepali")
    targets = ", ".join(scene_ids)
    extra = (
        f"\nExtra instruction from the writer: {instruction.strip()}\n"
        if instruction.strip()
        else ""
    )
    dialogue_rules = _dialogue_rules(project)
    return f"""You are editing an existing {language_name} short-drama script.

Rewrite ONLY these scenes: {targets}.
Every other scene must come back EXACTLY as it is in the current script below.

Character bible (canon — keep every fact; make dialogue fit each speaker):
{character_bible(document.characters)}

What a good rewrite does:
- Makes the scene land harder: clearer conflict, a real turn, a stronger closing beat.
- Uses natural spoken {language_name} in dialogue (Devanagari when the language is Nepali,
  no English mixed into dialogue) and keeps lines short enough for a phone viewer.
- Stays continuous with the scenes before and after it: same characters, same place,
  same time of day, nothing that contradicts a neighbouring scene.
- Every line of dialogue must fit the speaker's speech_style, personality, background
  and relationships; do not give two characters the same voice.
{dialogue_rules}- Keeps the existing "visual_prompt" style: a detailed ENGLISH prompt for an image model
  (who is in frame, action, location, lighting, camera framing, mood, clothing).
{extra}
Hard rules:
- Same number of scenes, same scene ids, same order.
- Keep the existing character ids; do not rename characters.
- Do not contradict or overwrite the character bible.
- Put every text value (titles, locations, action, emotion, dialogue, narration) in
  {language_name}; only "visual_prompt" stays in English.
- Do not add commentary.

Current script JSON:
{document.model_dump_json(indent=2)}

Return ONLY one JSON object with the same shape as the current script, containing the
full script: the rewritten scenes plus every untouched scene, unchanged.
"""


def merge_scene_rewrites(
    document: StoryDocument, rewritten: StoryDocument, scene_ids: list[str]
) -> StoryDocument:
    """Take only the rewritten target scenes; keep everything else from the original."""
    targets = set(scene_ids)
    by_id = {scene.id: scene for scene in rewritten.scenes}
    scenes = [by_id.get(scene.id, scene) if scene.id in targets else scene for scene in document.scenes]
    characters = list(document.characters)
    known = {character.id for character in characters}
    for character in rewritten.characters:
        if character.id not in known:
            characters.append(character)
            known.add(character.id)
    return document.model_copy(update={"scenes": scenes, "characters": characters})


def _provider_answer(
    settings: Settings,
    project: Project,
    prompt: str,
    provider: str,
    model: str,
    temperature: float,
    kind: str,
) -> str:
    """One raw answer from the chosen provider, logged to the AI console."""
    started = time.monotonic()

    def log(raw_text: str, error: str = "") -> None:
        ai_log_service.record(
            settings,
            project_id=project.id,
            kind=kind,
            provider=provider,
            model=model,
            request=prompt,
            response=raw_text,
            error=error,
            duration_ms=int((time.monotonic() - started) * 1000),
        )

    if provider in cloud_llm_service.PROVIDER_IDS:
        job_service.set_progress(settings, "one provider request in flight")
    try:
        if provider in cloud_llm_service.PROVIDER_IDS:
            raw = _cloud_generate(settings, provider, model, prompt, temperature)
        else:
            raw = _generate_with_retry(settings, model, prompt, temperature)
    except job_service.JobCancelled:
        raise
    except Exception as exc:  # keep the provider's output, then surface the error
        log(getattr(exc, "raw", "") or "", str(exc))
        raise
    log(raw)
    return raw


def rewrite_scenes(
    settings: Settings,
    project: Project,
    provider: str,
    model: str,
    temperature: float,
    scene_ids: list[str],
    instruction: str = "",
) -> GeneratedStory:
    """Regenerate only `scene_ids`, keeping every other scene exactly as saved."""
    if provider == "mock" or model == MOCK_MODEL:
        raise StoryGenerationError(
            "The mock provider cannot rewrite scenes; pick a real model."
        )
    existing = current_document(settings, project)
    if existing is None:
        raise StoryGenerationError("Generate a story before rewriting its scenes.")
    known = {scene.id for scene in existing.scenes}
    targets = [scene_id for scene_id in scene_ids if scene_id in known]
    if not targets:
        raise StoryGenerationError("None of the requested scenes are in this story.")

    prompt = build_rewrite_prompt(project, existing, targets, instruction)
    raw = _provider_answer(
        settings, project, prompt, provider, model, temperature, "story_rewrite"
    )
    job_service.set_progress(settings, "reading the rewritten scenes")
    rewritten, raw = _parse_with_repair(
        settings,
        project,
        prompt,
        temperature,
        raw,
        lambda text, temp: _provider_answer(
            settings, project, text, provider, model, temp, "story_rewrite"
        ),
    )
    merged = merge_scene_rewrites(existing, rewritten, targets)
    return GeneratedStory(merged, raw, prompt, provider, model)


def _mock_document(project: Project) -> dict:
    """Fixed sample story in the project's language, for development only."""
    if project.language != "ne":
        return _mock_document_english()
    return _mock_document_nepali(project)


def _mock_document_english() -> dict:
    return {
        "title": "The Last Bus",
        "language": "en",
        "logline": "A missed bus and a quiet stranger change how a student sees her father.",
        "synopsis": (
            "Maya misses the last bus home and starts walking. An older man keeps her company "
            "on the road, and by the time they reach her gate she realises he knew her father."
        ),
        "characters": [
            {
                "id": "character-1",
                "name": "Maya",
                "role": "main character",
                "appearance": "19-year-old student, short black hair, round face",
                "clothing": "blue college jacket and grey backpack",
                "personality": "stubborn, warm-hearted",
            },
            {
                "id": "character-2",
                "name": "The Stranger",
                "role": "supporting character",
                "appearance": "man in his sixties, grey moustache, deep laugh lines",
                "clothing": "faded brown shawl and worn sandals",
                "personality": "quiet, kind, unhurried",
            },
        ],
        "scenes": [
            {
                "id": "scene-001",
                "title": "The Empty Bus Stand",
                "location": "dusty roadside bus stand",
                "time": "night",
                "characters": ["character-1"],
                "action": "Maya runs to the stand as the last bus pulls away without her.",
                "emotion": "frustration",
                "dialogue": [
                    {"character_id": "character-1", "text": "No, no — wait! That was the last one."}
                ],
                "narration": "",
                "visual_prompt": (
                    "Cinematic film still, 19-year-old student with a grey backpack standing at a "
                    "dusty roadside bus stand at night, tail lights of a bus disappearing, "
                    "single street lamp, blue jacket, medium wide shot"
                ),
            },
            {
                "id": "scene-002",
                "title": "A Stranger on the Road",
                "location": "narrow village road",
                "time": "night",
                "characters": ["character-1", "character-2"],
                "action": "An older man falls into step beside her and offers to walk with her.",
                "emotion": "wariness turning to curiosity",
                "dialogue": [
                    {"character_id": "character-2", "text": "The road is long at this hour. Walk with me."},
                    {"character_id": "character-1", "text": "You don't even know where I'm going."},
                ],
                "narration": "",
                "visual_prompt": (
                    "Cinematic film still, two figures walking a narrow village road at night, young "
                    "woman in a blue jacket and an older man in a brown shawl, moonlight, "
                    "long shadows, wide shot"
                ),
            },
            {
                "id": "scene-003",
                "title": "The Name He Knew",
                "location": "lane outside Maya's house",
                "time": "late night",
                "characters": ["character-1", "character-2"],
                "action": "At her gate the stranger says her father's name and explains they worked together.",
                "emotion": "surprise, tenderness",
                "dialogue": [
                    {"character_id": "character-2", "text": "You have your father's stubbornness."},
                    {"character_id": "character-1", "text": "You knew him?"},
                ],
                "narration": "",
                "visual_prompt": (
                    "Cinematic film still, a young woman and an older man at a small wooden gate at "
                    "night, warm porch light, faces half in shadow, intimate close two-shot"
                ),
            },
        ],
    }


def _mock_document_nepali(project: Project) -> dict:
    return {
        "title": "गाउँको चिठ्ठी",
        "language": project.language,
        "logline": "पुरानो चिठ्ठीले आमा र छोरीबीचको टाढाइलाई नयाँ अर्थ दिन्छ।",
        "synopsis": (
            "पहाडी गाउँकी सीता सहरमा पढ्न जान हतारिएकी छिन्। घरको पुरानो सन्दुकमा "
            "भेटिएको आमाको चिठ्ठीले उनलाई आमाले गरेको त्याग सम्झाउँछ र उनी आफ्नो "
            "निर्णय फेरि सोच्न बाध्य हुन्छिन्।"
        ),
        "characters": [
            {
                "id": "character-1",
                "name": "सीता",
                "role": "मुख्य पात्र",
                "appearance": "२१ वर्षीया दुब्ली युवती, लामो कालो कपाल, उज्यालो आँखा",
                "clothing": "निलो कुर्ता सुरुवाल र रातो शल",
                "personality": "महत्वाकांक्षी तर भावुक",
            },
            {
                "id": "character-2",
                "name": "आमा",
                "role": "सहायक पात्र",
                "appearance": "४५ वर्षीया महिला, अनुहारमा थकान र माया",
                "clothing": "हरियो हुक्का र सेतो गुन्युचोलो",
                "personality": "शान्त, धैर्यवान्",
            },
        ],
        "scenes": [
            {
                "id": "scene-001",
                "title": "बिहानको गाउँ",
                "location": "पहाडी गाउँको आँगन",
                "time": "बिहान",
                "characters": ["character-1", "character-2"],
                "action": "सीता झोला मिलाउँदै छिन्, आमा चिया लिएर आउँछिन्।",
                "emotion": "हतार र हल्का दुःख",
                "dialogue": [
                    {"character_id": "character-2", "text": "चिया तातो छ, पिइहाल।"},
                    {"character_id": "character-1", "text": "आमा, गाडी छुट्यो भने फेरि वर्ष दिन कुर्नुपर्छ।"},
                ],
                "narration": "",
                "visual_prompt": (
                    "Cinematic film still, 21-year-old Nepali woman packing a bag in a hill "
                    "village courtyard at sunrise, mother in green blouse holding a cup of tea, "
                    "misty mountains behind, warm morning light, medium shot"
                ),
            },
            {
                "id": "scene-002",
                "title": "सन्दुकको चिठ्ठी",
                "location": "घरको भित्री कोठा",
                "time": "दिउँसो",
                "characters": ["character-1"],
                "action": "सीताले पुरानो सन्दुक खोल्दा पहेँलो चिठ्ठी भेट्छिन्।",
                "emotion": "अचम्म",
                "dialogue": [{"character_id": "character-1", "text": "यो त आमाको हस्ताक्षर हो!"}],
                "narration": "धुलो लागेको कागजमा आमाको सपना लेखिएको थियो।",
                "visual_prompt": (
                    "Close-up of a young Nepali woman opening a dusty wooden chest in a dim "
                    "village room, holding a yellowed letter, dust in a sunbeam, shallow depth of field"
                ),
            },
            {
                "id": "scene-003",
                "title": "आमाको सपना",
                "location": "आँगनको चौतारी",
                "time": "साँझ",
                "characters": ["character-1", "character-2"],
                "action": "सीताले चिठ्ठी पढेर आमालाई सोध्छिन्, आमा बोल्न हिचकिचाउँछिन्।",
                "emotion": "भावुक",
                "dialogue": [
                    {"character_id": "character-1", "text": "तपाईं पनि सहर जान चाहनुहुन्थ्यो?"},
                    {"character_id": "character-2", "text": "मेरो पालामा बाबा बिरामी हुनुहुन्थ्यो।"},
                ],
                "narration": "",
                "visual_prompt": (
                    "Two Nepali women sitting on a stone resting place at dusk, mother looking "
                    "at the horizon, daughter holding a letter, warm orange sky, wide shot"
                ),
            },
            {
                "id": "scene-004",
                "title": "नयाँ बाटो",
                "location": "गाउँको बस स्टप",
                "time": "बिहान",
                "characters": ["character-1", "character-2"],
                "action": "सीता बसमा चढ्नुअघि आमालाई अँगालो हाल्छिन् र फर्केर आउने वाचा गर्छिन्।",
                "emotion": "आशा",
                "dialogue": [
                    {"character_id": "character-1", "text": "म पढेर फर्केर आउँछु, आमा।"},
                    {"character_id": "character-2", "text": "जाऊ, तर आफ्नो गाउँ नबिर्सनु।"},
                ],
                "narration": "",
                "visual_prompt": (
                    "Cinematic film still, daughter hugging her mother at a rural bus stop in "
                    "the Nepali hills, old bus behind them, soft morning light, emotional, medium wide shot"
                ),
            },
        ],
    }


# --------------------------------------------------------------------------- #
# Persistence
# --------------------------------------------------------------------------- #

def _story_dir(settings: Settings, project: Project) -> Path:
    return storage.project_path(settings, project.dir_name) / "story"


def clear_story_files(settings: Settings, project: Project) -> None:
    """Remove the exported story files; a deleted story leaves no half-state."""
    shutil.rmtree(_story_dir(settings, project), ignore_errors=True)


def current_document(settings: Settings, project: Project) -> StoryDocument | None:
    """The latest saved story version, or None before generation."""
    with get_db(settings) as conn:
        row = conn.execute(
            "SELECT content FROM story_versions WHERE project_id = ? ORDER BY version DESC LIMIT 1",
            (project.id,),
        ).fetchone()
    if row is None:
        return None
    return StoryDocument.model_validate_json(row["content"])


def next_version(settings: Settings, project_id: str) -> int:
    with get_db(settings) as conn:
        row = conn.execute(
            "SELECT COALESCE(MAX(version), 0) AS v FROM story_versions WHERE project_id = ?",
            (project_id,),
        ).fetchone()
    return int(row["v"]) + 1


def save_version(
    settings: Settings,
    project: Project,
    generated: GeneratedStory,
    status: str = "generated",
    note: str = "",
) -> dict:
    version = next_version(settings, project.id)
    version_id = f"{project.id}:{version}"
    now = utcnow()
    document_json = generated.document.model_dump_json()
    with get_db(settings) as conn:
        conn.execute(
            """
            INSERT INTO story_versions
                (id, project_id, version, provider, model, status, note, prompt,
                 content, raw_response, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                version_id,
                project.id,
                version,
                generated.provider,
                generated.model,
                status,
                note,
                generated.prompt,
                document_json,
                generated.raw,
                now,
            ),
        )
        # A real version supersedes any autosaved editor draft.
        conn.execute("DELETE FROM story_drafts WHERE project_id = ?", (project.id,))
    return {
        "id": version_id,
        "project_id": project.id,
        "version": version,
        "provider": generated.provider,
        "model": generated.model,
        "status": status,
        "note": note,
        "created_at": now,
    }


def write_story_files(settings: Settings, project: Project, document: StoryDocument) -> None:
    story_dir = _story_dir(settings, project)
    story_dir.mkdir(parents=True, exist_ok=True)
    (story_dir / "story.json").write_text(document.model_dump_json(indent=2), encoding="utf-8")
    (story_dir / "scenes.json").write_text(
        json.dumps([scene.model_dump() for scene in document.scenes], ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    (story_dir / "story.md").write_text(render_markdown(document), encoding="utf-8")


def save_raw_response(settings: Settings, project: Project, raw: str) -> Path:
    story_dir = _story_dir(settings, project)
    story_dir.mkdir(parents=True, exist_ok=True)
    path = story_dir / "last-raw-response.txt"
    path.write_text(raw or "(empty response)", encoding="utf-8")
    return path


def render_markdown(document: StoryDocument) -> str:
    lines = [f"# {document.title}", "", f"**Logline:** {document.logline}", "", document.synopsis, ""]
    if document.characters:
        lines += ["## Characters", ""]
        for character in document.characters:
            lines.append(
                f"- **{character.name}** ({character.id}) — {character.role}. "
                f"Appearance: {character.appearance}. Clothing: {character.clothing}. "
                f"Personality: {character.personality}."
            )
        lines.append("")
    for index, scene in enumerate(document.scenes, start=1):
        lines += [
            f"## Scene {index}: {scene.title}",
            "",
            f"*Location:* {scene.location} · *Time:* {scene.time} · *Emotion:* {scene.emotion}",
            "",
            scene.action,
            "",
        ]
        names = {c.id: c.name for c in document.characters}
        for line in scene.dialogue:
            speaker = names.get(line.character_id, line.character_id or "—")
            lines.append(f"> **{speaker}:** {line.text}")
        if scene.dialogue:
            lines.append("")
        if scene.narration:
            lines += [f"*Narration:* {scene.narration}", ""]
        if scene.visual_prompt:
            lines += [f"*Visual prompt:* {scene.visual_prompt}", ""]
    return "\n".join(lines)
