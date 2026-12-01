"""Text-to-speech providers.

VoiceStudio (https://voicestudio.app, installed locally) is the real engine:
its bundled OmniVoice model speaks 600+ languages, including Nepali, and can
clone or design a distinct voice per character. The app is started on demand
and stays warm, so line-by-line generation is fast after the first request.

- `voicestudio` designs/clones a voice per character and speaks dialogue lines.
- `macos-say` still works for quick drafts; it has no Nepali voice.
- `mock` produces silent audio of the right length (timing + pipeline tests).
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path

import httpx

from ..config import Settings
from . import ffmpeg_service, job_service


class TTSUnavailable(RuntimeError):
    """The requested voice engine cannot speak this text/language."""


_VOICE_LINE = re.compile(r"^(?P<name>.+?)\s{2,}(?P<locale>[a-z]{2}_[A-Z]{2})\s+#")

LANGUAGE_NAMES = {"ne": "nepali", "en": "english", "hi": "hindi"}

# OmniVoice accepts a fixed instruction vocabulary (gender, age, pitch, accent,
# whisper) plus inline expressive tags. Emotions map onto those honestly rather
# than pretending there is a full acting model.
EMOTIONS: list[dict] = [
    {"id": "neutral", "name": "Neutral", "tag": "", "instruct": "", "speed": 1.0},
    {"id": "warm", "name": "Warm", "tag": "", "instruct": "low pitch", "speed": 0.95},
    {"id": "sad", "name": "Sad", "tag": "[sigh]", "instruct": "low pitch", "speed": 0.9},
    {"id": "happy", "name": "Happy", "tag": "[laughter]", "instruct": "", "speed": 1.05},
    {"id": "surprised", "name": "Surprised", "tag": "[surprise-ah]", "instruct": "", "speed": 1.05},
    {"id": "questioning", "name": "Questioning", "tag": "[question-en]", "instruct": "", "speed": 1.0},
    {"id": "tense", "name": "Tense", "tag": "", "instruct": "low pitch", "speed": 1.1},
    {"id": "whisper", "name": "Whisper", "tag": "", "instruct": "whisper", "speed": 0.95},
]

_EMOTION_BY_ID = {item["id"]: item for item in EMOTIONS}


def emotion_preset(emotion: str) -> dict:
    return _EMOTION_BY_ID.get((emotion or "neutral").strip(), _EMOTION_BY_ID["neutral"])


# OmniVoice has no free style prompt: `--instruct` only accepts voice-design
# attributes (gender, age, pitch, accent, whisper) and rejects style words with a
# 400. Pace is shaped by two honest levers: the speed parameter and inline tags.
# Pace words in the script's mood nudge the speed a little; when speech still does
# not fit the shot, the edit (a longer scene) handles it, never a time-stretch.
PACE_MIN, PACE_MAX = 0.9, 1.1
_PACE_SLOW = (
    "slow", "measured", "calm", "tired", "weary", "gentle", "quiet", "soft",
    "reflect", "sad", "धीमा", "शान्त", "थकित", "थाके", "उदास",
)
_PACE_FAST = (
    "quick", "fast", "hurry", "urgent", "rush", "panic", "excited", "frantic",
    "हतार", "हडबड", "छिटो", "उत्साह", "आत्त",
)


def pace_for(value: str) -> float:
    """A small speed nudge from the mood's pace words (1.0 when it says nothing)."""
    text = (value or "").casefold()
    if any(word in text for word in _PACE_FAST):
        return 1.06
    if any(word in text for word in _PACE_SLOW):
        return 0.95
    return 1.0


def clamp_pace(value: float) -> float:
    return round(max(PACE_MIN, min(PACE_MAX, float(value or 1.0))), 3)


_SENTENCE_END = ("।", ".", "?", "!", "…", "॥", ":", "—")


def paused_text(text: str) -> str:
    """Give merged lines the pauses a reader would take.

    Measured with the local engine: a full stop adds ~0.2 s and a blank line
    ~0.2 s more to the same words. Lines written on separate rows are therefore
    separated into paragraphs, with punctuation added only where a line has
    none, instead of being read as one run-on sentence.
    """
    parts = [part.strip() for part in (text or "").splitlines() if part.strip()]
    if len(parts) < 2:
        return (text or "").strip()
    fixed: list[str] = []
    for part in parts:
        if part.endswith(_SENTENCE_END):
            fixed.append(part)
        elif re.search(r"[\u0900-\u097F]", part):
            fixed.append(part + "।")
        else:
            fixed.append(part + ".")
    return "\n\n".join(fixed)


# Stories describe moods as prose ("wariness turning to curiosity", "हतार र हल्का
# दुःख"); OmniVoice can only act through its fixed presets, so the prose is
# matched against this vocabulary. Order breaks ties: the first emotion with the
# most keyword hits wins.
_MOOD_WORDS: dict[str, tuple[str, ...]] = {
    "whisper": ("whisper", "hushed", "murmur", "फुसफुस", "धीमा"),
    "tense": (
        "anger", "angry", "rage", "furious", "irritat", "frustrat", "fear",
        "afraid", "scared", "panic", "anxious", "nervous", "tense", "wari",
        "uneasy", "worr", "suspen", "hurry", "haste", "argu",
        "रिस", "क्रोध", "डर", "तनाव", "हतार", "झगडा", "चिन्ता", "आक्रोश",
        "आतंक", "हडबडाहट",
    ),
    "sad": (
        "sad", "sorrow", "grief", "cry", "tear", "mourn", "gloom", "lonely",
        "दुःख", "उदास", "रुन", "विषाद", "एक्लो", "पश्चात्ताप", "पछुतो",
        "निराशा", "remorse", "regret", "despair",
    ),
    "happy": (
        "happy", "joy", "laugh", "smile", "cheer", "playful", "delight",
        "खुसी", "हाँस", "रमाइलो", "आनन्द", "खुसीयाली", "मस्ती",
    ),
    "surprised": (
        "surpris", "shock", "startle", "astonish", "अचम्म", "छक्क", "विस्मय",
    ),
    "questioning": (
        "question", "curio", "wonder", "doubt", "skeptic", "confus",
        "प्रश्न", "जिज्ञासा", "शंका", "अलमल", "द्विविधा", "दोधार", "अनिश्चय",
    ),
    "warm": (
        "warm", "tender", "gentle", "affection", "love", "comfort", "hope",
        "kind", "fond", "माया", "आशा", "स्नेह", "कोमल", "भावुक",
    ),
}
_MOOD_ORDER = ("whisper", "tense", "sad", "happy", "surprised", "questioning", "warm")


def emotion_for(value: str) -> str:
    """A preset id for a preset name or a free-text mood.

    Unknown moods stay neutral rather than guessing an emotion the writer did
    not ask for.
    """
    text = (value or "").strip().casefold()
    if not text:
        return "neutral"
    if text in _EMOTION_BY_ID:
        return text
    best, score = "neutral", 0
    for emotion in _MOOD_ORDER:
        hits = sum(1 for word in _MOOD_WORDS[emotion] if word in text)
        if hits > score:
            best, score = emotion, hits
    return best


def say_voices() -> list[dict]:
    executable = shutil.which("say")
    if not executable:
        return []
    try:
        result = subprocess.run(
            [executable, "-v", "?"], capture_output=True, text=True, timeout=15, check=False
        )
    except (OSError, subprocess.SubprocessError):
        return []
    voices = []
    for line in (result.stdout or "").splitlines():
        match = _VOICE_LINE.match(line)
        if match:
            voices.append(
                {"name": match.group("name").strip(), "locale": match.group("locale")}
            )
    return voices


def _nepali_voices(voices: list[dict]) -> list[dict]:
    return [voice for voice in voices if voice["locale"].lower().startswith("ne")]


def voicestudio_cli(settings: Settings) -> str | None:
    candidate = Path(settings.voicestudio_cli).expanduser()
    if candidate.is_file():
        return str(candidate)
    return shutil.which("voicestudio")


def _running(settings: Settings) -> bool:
    url = settings.voicestudio_base_url
    try:
        with httpx.Client(timeout=1.5) as client:
            response = client.get(f"{url}/health")
            if response.status_code >= 500:
                response = client.get(f"{url}/")
        return response.status_code < 500
    except Exception:  # noqa: BLE001 - detection only
        return False


_WARMUP_LOCK = threading.Lock()
_WARMUP_AT = 0.0
_WARMUP_STATE = "idle"


def preload(settings: Settings) -> dict:
    """Warm VoiceStudio's TTS model in the background.

    `/setup/warmup` is VoiceStudio's own preload hook: it loads the model
    without synthesizing a throwaway take. Starting the desktop app can take
    longer than a request should, so this runs in a daemon thread.
    """
    global _WARMUP_AT, _WARMUP_STATE
    now = time.monotonic()
    with _WARMUP_LOCK:
        if _WARMUP_STATE == "warming":
            return {"status": "warming"}
        if _WARMUP_STATE == "warm" and now - _WARMUP_AT < 600:
            return {"status": "already_warm"}
        _WARMUP_STATE = "warming"
        _WARMUP_AT = now

    def worker() -> None:
        global _WARMUP_AT, _WARMUP_STATE
        try:
            ensure_running(settings)
            base = settings.voicestudio_base_url.rstrip("/")
            with httpx.Client(timeout=10) as client:
                response = client.post(f"{base}/setup/warmup")
                response.raise_for_status()
            with _WARMUP_LOCK:
                _WARMUP_STATE = "warm"
        except Exception:  # noqa: BLE001 - preloading is best effort
            # Let the next project open retry if the engine was not ready.
            with _WARMUP_LOCK:
                _WARMUP_STATE = "idle"
                _WARMUP_AT = 0.0

    threading.Thread(target=worker, name="voicestudio-preload", daemon=True).start()
    return {"status": "warming"}


def ensure_running(settings: Settings) -> None:
    """Start the VoiceStudio desktop app if its local backend is not up yet."""
    if _running(settings):
        return
    cli = voicestudio_cli(settings)
    if cli is None:
        raise TTSUnavailable(
            "VoiceStudio is not installed. Install it, or use macOS say / an upload."
        )
    resolved = Path(cli).resolve()
    app = next(
        (parent for parent in resolved.parents if parent.suffix == ".app"), None
    )
    try:
        subprocess.run(
            ["open", "-a", str(app) if app else "VoiceStudio"],
            check=False,
            timeout=20,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise TTSUnavailable(f"Could not start VoiceStudio: {exc}") from exc
    deadline = time.monotonic() + 45
    while time.monotonic() < deadline:
        if _running(settings):
            return
        time.sleep(0.75)
    raise TTSUnavailable(
        "VoiceStudio did not answer on "
        f"{settings.voicestudio_base_url}. Open the app once and try again."
    )


# What each engine can really do. The UI must not offer a control the selected
# engine ignores (VoiceStudio has no free style prompt: `--instruct` only takes
# voice-design attributes, and acting is done with presets/tags and speed).
VOICESTUDIO_CAPABILITIES = {
    "speed": True,
    "emotion": True,
    "emotion_tags": True,
    "clone": True,
    "voice_design": True,
    "style_prompt": False,
    "chunking": True,
}
SAY_CAPABILITIES = {
    "speed": True,
    "emotion": False,
    "emotion_tags": False,
    "clone": False,
    "voice_design": False,
    "style_prompt": False,
    "chunking": True,
}
MOCK_CAPABILITIES = {
    "speed": False,
    "emotion": False,
    "emotion_tags": False,
    "clone": False,
    "voice_design": False,
    "style_prompt": False,
    "chunking": False,
}


def voicestudio_status(settings: Settings) -> dict:
    cli = voicestudio_cli(settings)
    running = _running(settings) if cli else False
    return {
        "id": "voicestudio",
        "name": "VoiceStudio (local, OmniVoice)",
        "available": bool(cli),
        "running": running,
        "capabilities": VOICESTUDIO_CAPABILITIES,
        "base_url": settings.voicestudio_base_url,
        "nepali_supported": True,
        "languages": ["any"],
        "detail": (
            f"VoiceStudio is running at {settings.voicestudio_base_url}: 600+ languages, "
            "voice design/clone and expressive tags."
            if running
            else "VoiceStudio is installed; it starts automatically for the first line."
            if cli
            else "VoiceStudio was not found on this Mac."
        ),
    }


def providers(settings: Settings) -> list[dict]:
    """Real engines first; the silent mock is only a last resort."""
    voices = say_voices()
    nepali = _nepali_voices(voices)
    say_available = bool(shutil.which("say"))
    return [
        voicestudio_status(settings),
        {
            "id": "macos-say",
            "name": "macOS say",
            "available": say_available,
            "capabilities": SAY_CAPABILITIES,
            "languages": sorted({voice["locale"] for voice in voices}),
            "nepali_supported": bool(nepali),
            "detail": (
                f"{len(voices)} voices installed; no Nepali voice found."
                if say_available and not nepali
                else (
                    f"{len(voices)} voices installed."
                    if say_available
                    else "The `say` command is not available on this Mac."
                )
            ),
        },
        {
            "id": "mock",
            "name": "Mock narration (silent, FFmpeg)",
            "available": bool(ffmpeg_service.binary("ffmpeg")),
            "capabilities": MOCK_CAPABILITIES,
            "languages": ["any"],
            "detail": "Silent audio with realistic timing, for building the pipeline.",
        },
    ]


def default_provider(settings: Settings) -> str:
    """The engine a scene is voiced with when none was chosen explicitly.

    VoiceStudio is the real engine: it speaks 600+ languages and keeps a
    designed/cloned voice per character. `mock` is silent, so it is never
    selected automatically while a real engine is installed.
    """
    if voicestudio_cli(settings) is not None:
        return "voicestudio"
    if shutil.which("say"):
        return "macos-say"
    return "mock"


def detect_language(text: str, fallback: str = "en") -> str:
    """Per-line language: Devanagari is Nepali, Latin text is English.

    Stories mix languages (an English line in a Nepali scene); forcing the
    project language would mispronounce one of them.
    """
    if re.search(r"[\u0900-\u097F]", text or ""):
        return "ne"
    if re.search(r"[A-Za-z]", text or ""):
        return "en"
    return fallback


def estimate_duration(text: str, scene_duration: float) -> float:
    """Rough speaking time so mock audio lines up with the scene."""
    characters = max(1, len(text.strip()))
    seconds = characters / 13.0
    return round(max(1.5, min(scene_duration, seconds)), 2)


# --------------------------------------------------------------------------- #
# VoiceStudio CLI
# --------------------------------------------------------------------------- #

def _cli_json(settings: Settings, args: list[str], timeout: float = 180) -> dict | list:
    cli = voicestudio_cli(settings)
    if cli is None:
        raise TTSUnavailable("VoiceStudio is not installed on this Mac.")
    ensure_running(settings)
    try:
        result = subprocess.run(
            [cli, *args, "--json"],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise TTSUnavailable(
            f"VoiceStudio did not finish within {timeout:.0f}s."
        ) from exc
    except OSError as exc:
        raise TTSUnavailable(f"Could not run the VoiceStudio CLI: {exc}") from exc

    if result.returncode != 0:
        message = (result.stderr or result.stdout or "").strip()
        try:
            payload = json.loads(message)
            message = (
                payload.get("error", {}).get("message")
                if isinstance(payload, dict)
                else message
            )
        except json.JSONDecodeError:
            pass
        raise TTSUnavailable(f"VoiceStudio: {str(message)[:400]}")

    text = (result.stdout or "").strip()
    if not text:
        return {}
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise TTSUnavailable(f"VoiceStudio returned unexpected output: {text[:200]}") from exc


def list_voices(settings: Settings) -> list[dict]:
    try:
        data = _cli_json(settings, ["voices", "list"], timeout=30)
    except TTSUnavailable:
        return []
    if isinstance(data, dict):
        data = data.get("voices") or data.get("items") or []
    return [
        {
            "id": str(item.get("id") or ""),
            "name": item.get("name") or "",
            "language": item.get("language") or "",
            "kind": item.get("kind") or "",
        }
        for item in data
        if isinstance(item, dict) and item.get("id")
    ]


def design_voice(
    settings: Settings,
    *,
    name: str,
    description: str,
    language: str = "en",
) -> dict:
    lang = LANGUAGE_NAMES.get(language, language or "english")
    data = _cli_json(
        settings,
        [
            "voices",
            "design",
            "--name",
            name[:80],
            "--description",
            description[:500],
            "--language",
            lang,
        ],
        timeout=120,
    )
    if not isinstance(data, dict) or not data.get("id"):
        raise TTSUnavailable("VoiceStudio did not return the new voice.")
    return {"id": data["id"], "name": data.get("name") or name, "language": lang}


def clone_voice(
    settings: Settings,
    *,
    name: str,
    audio_path: Path,
    language: str = "en",
) -> dict:
    lang = LANGUAGE_NAMES.get(language, language or "english")
    data = _cli_json(
        settings,
        [
            "voices",
            "clone",
            "--name",
            name[:80],
            "--audio",
            str(audio_path),
            "--language",
            lang,
        ],
        timeout=300,
    )
    if not isinstance(data, dict) or not data.get("id"):
        raise TTSUnavailable("VoiceStudio did not return the cloned voice.")
    return {"id": data["id"], "name": data.get("name") or name, "language": lang}


def _trim_silence(path: Path) -> None:
    """Tighten leading/trailing silence so line timing starts on the word."""
    trimmed = path.with_suffix(".trim.wav")
    try:
        ffmpeg_service.run(
            [
                "-y",
                "-loglevel",
                "error",
                "-i",
                str(path),
                "-af",
                "silenceremove=start_periods=1:start_threshold=-45dB:start_silence=0.05,"
                "areverse,"
                "silenceremove=start_periods=1:start_threshold=-45dB:start_silence=0.05,"
                "areverse",
                "-ar",
                "48000",
                "-ac",
                "1",
                "-c:a",
                "pcm_s16le",
                str(trimmed),
            ],
            timeout=120,
        )
        if trimmed.is_file() and trimmed.stat().st_size > 1024:
            trimmed.replace(path)
    except ffmpeg_service.FFmpegError:
        pass
    finally:
        trimmed.unlink(missing_ok=True)


def speak(
    settings: Settings,
    *,
    text: str,
    out_path: Path,
    voice: str,
    language: str = "en",
    emotion: str = "neutral",
    instruct: str = "",
    speed: float = 1.0,
    with_tag: bool = True,
    with_instruct: bool = True,
) -> dict:
    """Speak one line with a saved VoiceStudio voice.

    `with_tag` adds the emotion's inline cue (a sigh, laughter); `with_instruct`
    merges the emotion's voice attribute. Narration turns the latter off so the
    narrator keeps the identity it was designed with.
    """
    if not text.strip():
        raise TTSUnavailable("There is no text to speak.")
    if not voice.strip():
        raise TTSUnavailable("Pick a character voice first.")
    preset = emotion_preset(emotion)
    spoken = f"{preset['tag']} {text}".strip() if preset["tag"] and with_tag else text
    out_path.parent.mkdir(parents=True, exist_ok=True)
    args = [
        "speak",
        spoken,
        "--voice",
        voice,
        "--language",
        LANGUAGE_NAMES.get(language, language or "english"),
        "--speed",
        f"{max(0.5, min(2.0, float(speed or 1.0))):.2f}",
        "-o",
        str(out_path),
        "--overwrite",
    ]
    tone = ", ".join(
        dict.fromkeys(
            item
            for item in [preset["instruct"] if with_instruct else "", instruct.strip()]
            if item
        )
    )
    if tone:
        args += ["--instruct", tone]
    _cli_json(settings, args, timeout=600)
    if not out_path.is_file() or out_path.stat().st_size < 1024:
        raise TTSUnavailable("VoiceStudio produced no audio.")
    _trim_silence(out_path)
    info = ffmpeg_service.probe(out_path)
    if not info.get("duration_sec"):
        raise TTSUnavailable("The generated voice file has no readable duration.")
    return {
        "provider": "voicestudio",
        "voice": voice,
        "emotion": preset["id"],
        "duration_sec": info["duration_sec"],
        "audio_codec": info.get("audio_codec"),
        "silent": False,
    }


def default_voice(settings: Settings, language: str = "en") -> str:
    """A saved voice for whole-scene narration when none was chosen."""
    voices = list_voices(settings)
    if voices:
        return voices[0]["id"]
    created = design_voice(
        settings,
        name="Narrator",
        description="A warm, clear, cinematic narrator. Natural pace, low register.",
        language=language,
    )
    return created["id"]


FIT_TOLERANCE_SEC = 0.05
# Above this, speeding a take up sounds wrong; refusing beats shipping a cut.
MAX_FIT_SPEED = 1.6


def fit_to_scene(path: Path, scene_duration: float) -> dict:
    """Make a whole-scene take fit its clip without losing words.

    Narration was previously cut at the end of the scene, which silently threw
    away most of a long take. A small speed-up keeps every word; a take that
    would need more than `MAX_FIT_SPEED` is refused with a clear message.
    """
    info = ffmpeg_service.probe(path)
    duration = float(info.get("duration_sec") or 0.0)
    if not duration or duration <= scene_duration:
        return {"duration_sec": duration or None, "fit_speed": 1.0}

    target = max(0.5, scene_duration - FIT_TOLERANCE_SEC)
    speed = duration / target
    if speed > MAX_FIT_SPEED:
        raise TTSUnavailable(
            f"This take is {duration:.1f}s but the scene is {scene_duration:.1f}s. "
            f"Fitting it would need a {speed:.1f}x speed-up, which audibly distorts "
            "the voice. Shorten the text, split it into dialogue lines, or use a "
            "longer clip."
        )

    fitted = path.with_suffix(".fit.wav")
    try:
        ffmpeg_service.run(
            [
                "-y",
                "-loglevel",
                "error",
                "-i",
                str(path),
                "-af",
                f"atempo={speed:.4f}",
                "-ar",
                "48000",
                "-ac",
                "1",
                "-c:a",
                "pcm_s16le",
                str(fitted),
            ],
            timeout=180,
        )
        if not fitted.is_file() or fitted.stat().st_size < 1024:
            raise TTSUnavailable("Could not fit the take into the scene.")
        fitted.replace(path)
    finally:
        fitted.unlink(missing_ok=True)

    return {
        "duration_sec": ffmpeg_service.probe(path).get("duration_sec"),
        "fit_speed": round(speed, 3),
    }


def narrate(
    settings: Settings,
    provider: str,
    *,
    text: str,
    language: str,
    out_path: Path,
    scene_duration: float,
    voice: str = "",
    emotion: str = "neutral",
    instruct: str = "",
    speed: float = 1.0,
) -> dict:
    if not text.strip():
        raise TTSUnavailable("There is no dialogue or narration to speak in this scene.")
    provider = (provider or "").strip() or default_provider(settings)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    # Speak the language the text is written in, not the project's setting: an
    # English voice reading Devanagari spells letters out for minutes.
    spoken = detect_language(text, language)

    if provider == "mock":
        return {
            **_mock_silence(out_path, estimate_duration(text, scene_duration)),
            "language": spoken,
            "fit_speed": 1.0,
        }
    if provider == "macos-say":
        info = _say(text, spoken, voice, out_path)
    elif provider == "voicestudio":
        info = speak(
            settings,
            text=text,
            out_path=out_path,
            voice=voice or default_voice(settings, spoken),
            language=spoken,
            emotion=emotion,
            instruct=instruct,
            speed=speed,
            # The narrator keeps its designed identity; only the emotion's
            # inline cue and pace shape the read.
            with_instruct=False,
        )
    else:
        raise TTSUnavailable(f"Unknown TTS provider: {provider}")
    # Keep the take the length it was spoken. Scenes are planned around their
    # voice (and hold the last frame when the clip is shorter), so squeezing a
    # take into an old, shorter clip would only distort it.
    duration = ffmpeg_service.probe(out_path).get("duration_sec")
    return {
        **info,
        "duration_sec": duration or info.get("duration_sec"),
        "language": spoken,
        "fit_speed": 1.0,
    }


def _mock_silence(out_path: Path, duration: float) -> dict:
    ffmpeg_service.run(
        [
            "-y",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "anullsrc=r=48000:cl=stereo",
            "-t",
            f"{duration:.2f}",
            "-c:a",
            "pcm_s16le",
            str(out_path),
        ]
    )
    info = ffmpeg_service.probe(out_path)
    return {
        "provider": "mock",
        "duration_sec": info.get("duration_sec") or duration,
        "audio_codec": info.get("audio_codec"),
        "silent": True,
    }


def _say(text: str, language: str, voice: str, out_path: Path) -> dict:
    executable = shutil.which("say")
    if not executable:
        raise TTSUnavailable("The `say` command is not available on this Mac.")

    if language == "ne":
        raise TTSUnavailable(
            "macOS has no Nepali voice installed, so it cannot read Devanagari naturally. "
            "Use VoiceStudio or upload a recording."
        )

    locale = {"en": "en_US", "hi": "hi_IN"}.get(language, "en_US")
    chosen = voice.strip()
    if not chosen:
        voices = say_voices()
        match = next((item for item in voices if item["locale"] == locale), None)
        if match is None:
            raise TTSUnavailable(f"No installed macOS voice speaks {locale}.")
        chosen = match["name"]

    aiff = out_path.with_suffix(".aiff")
    process = job_service.run_process(
        [executable, "-v", chosen, "-o", str(aiff), text],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        timeout=180,
    )
    if process.returncode != 0:
        raise TTSUnavailable(
            "macOS say failed: " + (process.stderr or "").strip()[:200]
        )
    try:
        ffmpeg_service.run(
            [
                "-y",
                "-loglevel",
                "error",
                "-i",
                str(aiff),
                "-ar",
                "48000",
                "-ac",
                "2",
                "-c:a",
                "pcm_s16le",
                str(out_path),
            ]
        )
    finally:
        aiff.unlink(missing_ok=True)

    info = ffmpeg_service.probe(out_path)
    return {
        "provider": "macos-say",
        "voice": chosen,
        "duration_sec": info.get("duration_sec"),
        "audio_codec": info.get("audio_codec"),
        "silent": False,
    }
