"""Split prepared dialogue into TTS-friendly chunks.

Chunks keep the speaker's order and carry a stable id plus a pause class, so a
line can be synthesized, previewed and re-generated chunk by chunk.
"""

from __future__ import annotations

import re

SENTENCE_END = "।?!."
_SENTENCE = re.compile(rf"[^{re.escape(SENTENCE_END)}\n]+[{re.escape(SENTENCE_END)}]*")
_PHRASE = re.compile(r"(?<=[,;:—])\s*")


def _split_phrases(sentence: str, max_chars: int) -> list[str]:
    phrases = [part.strip() for part in _PHRASE.split(sentence) if part.strip()]
    pieces: list[str] = []
    current = ""
    for phrase in phrases:
        candidate = f"{current} {phrase}".strip()
        if current and len(candidate) > max_chars:
            pieces.append(current)
            current = phrase
        else:
            current = candidate
    if current:
        pieces.append(current)
    return pieces


def _split_words(phrase: str, max_chars: int) -> list[str]:
    pieces: list[str] = []
    current = ""
    for word in phrase.split():
        candidate = f"{current} {word}".strip()
        if current and len(candidate) > max_chars:
            pieces.append(current)
            current = word
        else:
            current = candidate
    if current:
        pieces.append(current)
    return pieces


def chunk(text: str, max_chars: int = 180) -> list[dict]:
    """Chunks of at most ~`max_chars`, split on sentences, then phrases, then words."""
    limit = max(40, int(max_chars or 180))
    raw: list[tuple[str, str]] = []
    for sentence in _SENTENCE.findall(text or ""):
        sentence = sentence.strip()
        if not sentence:
            continue
        if len(sentence) <= limit:
            raw.append((sentence, "sentence"))
            continue
        for phrase in _split_phrases(sentence, limit):
            if len(phrase) <= limit:
                raw.append((phrase, "phrase"))
            else:
                raw.extend((piece, "phrase") for piece in _split_words(phrase, limit))
    return [
        {
            "id": f"c{position}",
            "text": value,
            "pause": "line" if position == len(raw) else pause,
            "chars": len(value),
        }
        for position, (value, pause) in enumerate(raw, start=1)
    ]
