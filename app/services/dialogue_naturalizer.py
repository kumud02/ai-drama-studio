"""Nepali dialogue naturalizer.

Approved screenplay dialogue is never rewritten in place. This service asks the
configured local text model for a spoken variant, validates it, and returns it
together with UI-only quality flags; the review panel saves it as a draft until
the user accepts it. The prompt lives in `app/prompts/nepali_naturalizer.txt`
so it can be tuned without touching code.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from ..config import Settings
from . import story_service

PROMPT_PATH = (
    Path(__file__).resolve().parent.parent / "prompts" / "nepali_naturalizer.txt"
)

# Codes and their review-panel wording. The same codes are stored in SQLite.
FLAG_MESSAGES: dict[str, str] = {
    "english": "Contains English letters; spoken dialogue should be Devanagari only.",
    "too_formal": "Sounds formal or written rather than spoken.",
    "too_long": "Much longer than the original line; hard to say in one breath.",
    "unclear": "The model marked this line as unclear.",
    "narration": "Looks like narration or a stage direction, not dialogue.",
    "empty": "The model returned no dialogue.",
    "unstructured": "The model did not return JSON; this is its raw text.",
}

# Formal/written markers that rarely belong in everyday speech.
_FORMAL = (
    "कृपया",
    "तसर्थ",
    "अत्यन्त",
    "सम्माननीय",
    "अवगत",
    "उपस्थित",
    "सूचित",
    "गर्नुहुन्छ",
    "हुनुहुन्छ",
)
_DEVANAGARI = re.compile(r"[\u0900-\u097F]")
_LATIN = re.compile(r"[A-Za-z]")
# Only bracketed or starred text is unambiguously narration. Verbs like
# "भनिन्" ("she said") appear in ordinary reported speech, so they are not
# treated as stage directions.
_NARRATION = re.compile(r"[*\[\]{}]|\(|\)")
_LABEL = re.compile(r"^\s*(?:dialogue|spoken|नेपाली|संवाद)\s*[:：]\s*", re.IGNORECASE)
_QUOTES = "\"'`“”‘’«»"


class NaturalizerError(RuntimeError):
    """The naturalizer could not produce a usable line."""


def system_prompt() -> str:
    """The tunable system prompt, read fresh so an edit needs no restart."""
    return PROMPT_PATH.read_text(encoding="utf-8").strip()


def build_prompt(
    original: str,
    *,
    scene: str = "",
    speaker: str = "",
    personality: str = "",
    relationships: str = "",
    speech_style: str = "",
    emotion: str = "",
) -> str:
    """System prompt plus one concrete request, as Ollama's single prompt."""
    details = [
        ("SCENE CONTEXT", scene),
        ("SPEAKER", speaker),
        ("SPEAKER PERSONALITY", personality),
        ("RELATIONSHIPS", relationships),
        ("SPEECH STYLE", speech_style),
        ("INTENDED EMOTION / DELIVERY", emotion),
        ("LANGUAGE RULE", "Spoken dialogue is Nepali only, in Devanagari script."),
        ("ORIGINAL DIALOGUE", original),
    ]
    body = "\n".join(f"{label}:\n{value}" for label, value in details if value.strip())
    return f"{system_prompt()}\n\n{body}\n\nReturn the JSON object now."


def clean_dialogue(text: str) -> str:
    """Strip labels, wrapping quotes and stray whitespace from model output."""
    value = (text or "").strip()
    value = _LABEL.sub("", value).strip()
    if len(value) >= 2 and value[0] in _QUOTES and value[-1] in _QUOTES:
        value = value[1:-1].strip()
    return re.sub(r"[ \t]+", " ", value).strip()


def _json_object(raw: str) -> dict | None:
    """Pull the first JSON object out of a model answer, fenced or bare."""
    for candidate in [raw, *re.findall(r"```(?:json)?\s*(.*?)```", raw, re.DOTALL)]:
        candidate = (candidate or "").strip()
        start, end = candidate.find("{"), candidate.rfind("}")
        if start == -1 or end <= start:
            continue
        try:
            parsed = json.loads(candidate[start : end + 1], strict=False)
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, dict):
            return parsed
    return None


def assess(text: str, original: str = "", model_flags: list[str] | None = None) -> list[dict]:
    """Quality flags for the review UI. Never spoken, never used to rewrite."""
    value = (text or "").strip()
    flags: list[str] = []
    if not value:
        flags.append("empty")
    if _LATIN.search(value):
        flags.append("english")
    if any(marker in value for marker in _FORMAL):
        flags.append("too_formal")
    if _NARRATION.search(value):
        flags.append("narration")
    if value and len(value) > max(90.0, len(original.strip()) * 2.0):
        flags.append("too_long")
    # The model's own judgements are noisy (it flagged a colloquial line as
    # formal); "unclear" is the one flag only it can meaningfully raise.
    for flag in model_flags or []:
        if isinstance(flag, str) and flag.strip().lower() == "unclear":
            flags.append("unclear")
    # Keep the stored order stable and drop duplicates.
    seen: list[str] = []
    for code in flags:
        if code not in seen:
            seen.append(code)
    return [{"code": code, "message": FLAG_MESSAGES[code]} for code in seen]


def parse_output(raw: str) -> dict:
    """Return `{"dialogue", "flags"}` from a model answer, or raise."""
    data = _json_object(raw)
    if data is None:
        # A plain answer is still usable when it is a short Devanagari line;
        # anything else is an error the reviewer must see, not a silent guess.
        plain = clean_dialogue(raw)
        if plain and _DEVANAGARI.search(plain) and "\n" not in plain and len(plain) <= 400:
            return {"dialogue": plain, "flags": ["unstructured"]}
        raise NaturalizerError(
            "The model did not return the agreed JSON. Try another local model."
        )
    dialogue = clean_dialogue(str(data.get("dialogue") or ""))
    flags = [item for item in data.get("flags") or [] if isinstance(item, str)]
    if "unstructured" in flags:
        flags.remove("unstructured")
    return {"dialogue": dialogue, "flags": flags}


def naturalize(
    settings: Settings,
    model: str,
    original: str,
    *,
    scene: str = "",
    speaker: str = "",
    personality: str = "",
    relationships: str = "",
    speech_style: str = "",
    emotion: str = "",
    temperature: float = 0.5,
) -> dict:
    """Ask the local model for one spoken variant of `original`.

    Returns `{"dialogue", "flags", "raw"}`; raises `NaturalizerError` with a
    clear message when Ollama is unavailable or the answer is unusable.
    """
    original = (original or "").strip()
    if not original:
        raise NaturalizerError("There is no dialogue to naturalize.")
    model = (model or "").strip()
    if not model:
        raise NaturalizerError("Choose a local model for the naturalizer.")
    prompt = build_prompt(
        original,
        scene=scene,
        speaker=speaker,
        personality=personality,
        relationships=relationships,
        speech_style=speech_style,
        emotion=emotion,
    )
    try:
        raw = story_service.local_text(settings, model, prompt, temperature)
    except story_service.StoryGenerationError as exc:
        raise NaturalizerError(str(exc)) from exc
    parsed = parse_output(raw)
    judge_flags = list(parsed["flags"])
    if "\n" in parsed["dialogue"]:
        judge_flags.append("narration")
    return {
        "dialogue": parsed["dialogue"],
        "flags": assess(parsed["dialogue"], original, judge_flags),
        "raw": raw,
    }
