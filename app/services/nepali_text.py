"""Nepali text preparation for speech synthesis.

Nothing here rewrites approved dialogue: normalization and the pronunciation
dictionary are applied to the text the reviewer already accepted, and detected
numbers or English tokens are only *suggested* — the reviewer decides in the UI.
"""

from __future__ import annotations

import json
import re
import unicodedata
from pathlib import Path

from ..config import Settings
from ..models.project import Project
from . import storage

# Control/format characters that copy-paste adds and a reader would stumble on.
_CONTROL = re.compile(
    "[\u0000-\u0008\u000b-\u001f\u007f\u200b-\u200f\u202a-\u202e\u2060\ufeff]"
)
_QUOTES = str.maketrans(
    {"\u201c": '"', "\u201d": '"', "\u2018": "'", "\u2019": "'", "\u201e": '"', "\u2013": "-", "\u2014": "-", "\u2212": "-"}
)
_SPACES = re.compile(r"[ \t]+")
_NEWLINE_SPACES = re.compile(r" *\n *")

_ONES = (
    "शून्य", "एक", "दुई", "तीन", "चार", "पाँच", "छ", "सात", "आठ", "नौ",
    "दस", "एघार", "बाह्र", "तेह्र", "चौध", "पन्ध्र", "सोह्र", "सत्र", "अठार", "उन्नाइस",
)
_TENS = {2: "बीस", 3: "तीस", 4: "चालीस", 5: "पचास", 6: "साठी", 7: "सत्तरी", 8: "असी", 9: "नब्बे"}

# Units the engine would otherwise read as symbols or English.
_UNIT_WORDS = (
    ("%", "प्रतिशत"),
    ("प्रतिशत", "प्रतिशत"),
    ("रुपैयाँ", "रुपैयाँ"),
    ("रु", "रुपैयाँ"),
    ("rs", "रुपैयाँ"),
    ("kg", "किलो"),
    ("किलो", "किलो"),
    ("km", "किलोमिटर"),
    ("किमी", "किलोमिटर"),
    ("मिटर", "मिटर"),
    ("सेकेन्ड", "सेकेन्ड"),
    ("मिनेट", "मिनेट"),
    ("घण्टा", "घण्टा"),
)

_NUMBER = re.compile(
    r"(?<![\w])(\d+(?:[.,]\d+)?)(\s*(?:%|प्रतिशत|रुपैयाँ|रु\.?|Rs\.?|किलो|केजी|kg|km|किमी|मिटर|सेकेन्ड|मिनेट|घण्टा))?",
    re.IGNORECASE,
)
_LATIN = re.compile(r"[A-Za-z][A-Za-z0-9'._-]*")


def number_to_nepali(value: int) -> str:
    """Spell a non-negative integer the way a Nepali reader says it."""
    value = int(value)
    if value < 0:
        return "माइनस " + number_to_nepali(-value)
    if value < 20:
        return _ONES[value]
    if value < 100:
        tens, rest = divmod(value, 10)
        return _TENS[tens] + (f" {_ONES[rest]}" if rest else "")
    if value < 1000:
        hundreds, rest = divmod(value, 100)
        return f"{_ONES[hundreds]} सय" + (f" {number_to_nepali(rest)}" if rest else "")
    if value < 100_000:
        thousands, rest = divmod(value, 1000)
        return f"{number_to_nepali(thousands)} हजार" + (
            f" {number_to_nepali(rest)}" if rest else ""
        )
    lakhs, rest = divmod(value, 100_000)
    return f"{number_to_nepali(lakhs)} लाख" + (f" {number_to_nepali(rest)}" if rest else "")


def spoken_number(text: str) -> str:
    """`12.5` -> `बाह्र दशमलव पाँच`."""
    cleaned = text.replace(",", "").strip()
    whole, _, fraction = cleaned.partition(".")
    spoken = number_to_nepali(int(whole or 0))
    if fraction:
        spoken += " दशमलव " + " ".join(_ONES[int(digit)] for digit in fraction if digit.isdigit())
    return spoken


def normalize(text: str) -> str:
    """NFC, no invisible control characters, straight quotes, tidy spacing."""
    value = unicodedata.normalize("NFC", text or "")
    # Non-breaking spaces arrive from web copy-paste and read as one long word.
    value = value.replace("\u00a0", " ")
    value = value.translate(_QUOTES)
    value = _CONTROL.sub("", value)
    value = _SPACES.sub(" ", value)
    value = _NEWLINE_SPACES.sub("\n", value)
    return value.strip()


def _unit_word(unit: str) -> str:
    lowered = (unit or "").strip().lower().rstrip(".")
    for prefix, word in _UNIT_WORDS:
        if lowered == prefix.lower():
            return word
    return ""


def find_replacements(text: str) -> list[dict]:
    """Numbers, units and English tokens that may be pronounced badly."""
    found: list[dict] = []
    for match in _NUMBER.finditer(text or ""):
        unit = (match.group(2) or "").strip()
        suggestion = spoken_number(match.group(1))
        unit_word = _unit_word(unit)
        if unit_word:
            suggestion = f"{suggestion} {unit_word}"
        found.append(
            {
                "start": match.start(),
                "end": match.end(),
                "text": match.group(0),
                "kind": "number",
                "suggestion": suggestion,
            }
        )
    for match in _LATIN.finditer(text or ""):
        found.append(
            {
                "start": match.start(),
                "end": match.end(),
                "text": match.group(0),
                "kind": "english",
                # A proper name may already be right; only the reviewer decides.
                "suggestion": match.group(0),
            }
        )
    found.sort(key=lambda item: item["start"])
    return found


def dictionary_path(settings: Settings, project: Project) -> Path:
    return storage.project_path(settings, project.dir_name) / "pronunciation.json"


def load_dictionary(settings: Settings, project: Project) -> dict[str, str]:
    path = dictionary_path(settings, project)
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {
        str(key).strip(): str(value).strip()
        for key, value in data.items()
        if str(key).strip() and str(value).strip()
    }


def save_dictionary(
    settings: Settings, project: Project, mapping: dict[str, str]
) -> dict[str, str]:
    cleaned = {
        str(key).strip(): str(value).strip()
        for key, value in mapping.items()
        if str(key).strip() and str(value).strip()
    }
    path = dictionary_path(settings, project)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(cleaned, ensure_ascii=False, indent=2), encoding="utf-8")
    return cleaned


def apply_dictionary(text: str, mapping: dict[str, str]) -> str:
    """Replace only the exact words the reviewer approved, longest first."""
    value = text or ""
    for source in sorted(mapping, key=len, reverse=True):
        value = value.replace(source, mapping[source])
    return value


def prepare_for_speech(settings: Settings, project: Project, text: str) -> str:
    """Normalize and apply the project's approved pronunciation mappings."""
    return apply_dictionary(normalize(text), load_dictionary(settings, project))
