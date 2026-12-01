"""Application settings.

Everything here is local: no cloud service is ever contacted.
Values can be overridden with a `.env` file in the project root or with
environment variables (see `.env.example`).
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent  # ai-drama-studio/app
PROJECT_ROOT = BASE_DIR.parent  # ai-drama-studio

APP_NAME = "AI Drama Studio"
APP_VERSION = "0.1.0"


def _read_dotenv(path: Path) -> None:
    """Load simple KEY=VALUE lines so we don't need python-dotenv."""
    if not path.is_file():
        return
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key:
            os.environ.setdefault(key, value)


@dataclass(frozen=True)
class Settings:
    data_dir: Path = PROJECT_ROOT / "data"
    host: str = "127.0.0.1"
    port: int = 8000
    ollama_base_url: str = "http://127.0.0.1:11434"
    # Story generation on a 16 GB machine can take several minutes; read timeout.
    ollama_timeout: float = 600.0
    # Short timeout used by the health/dashboard status checks.
    health_timeout: float = 2.0
    # Local ComfyUI server (candidate image engine; detected, not required).
    comfyui_base_url: str = "http://127.0.0.1:8188"
    # Local VoiceStudio app: real multi-voice TTS (600+ languages, Nepali included).
    voicestudio_base_url: str = "http://127.0.0.1:3900"
    voicestudio_cli: str = "/Applications/VoiceStudio.app/Contents/Resources/cli/voicestudio"
    # Upload limit for reference images / imported audio.
    max_upload_mb: int = 25
    # How many scenes a batch (images, clips, voice, lip sync) may process at the
    # same time. 1 is sequential. Engines that already own a GPU (Draw Things,
    # LTX-Video) usually gain nothing from more than one call at a time.
    batch_workers: int = 1
    # Optional cloud story providers. Keys are read from the environment only and
    # are never returned by the API.
    openai_api_key: str = ""
    openai_base_url: str = "https://api.openai.com/v1"
    openai_model: str = "gpt-4o-mini"
    gemini_api_key: str = ""
    gemini_base_url: str = "https://generativelanguage.googleapis.com/v1beta"
    gemini_model: str = "gemini-2.5-flash"
    cloud_timeout: float = 300.0

    @property
    def projects_dir(self) -> Path:
        return self.data_dir / "projects"

    @property
    def db_path(self) -> Path:
        return self.data_dir / "app.db"

    @property
    def static_dir(self) -> Path:
        return BASE_DIR / "static"

    @property
    def templates_dir(self) -> Path:
        return BASE_DIR / "templates"

    def ensure_dirs(self) -> None:
        self.projects_dir.mkdir(parents=True, exist_ok=True)

    @classmethod
    def from_env(cls) -> "Settings":
        _read_dotenv(PROJECT_ROOT / ".env")
        data_dir = os.environ.get("ADS_DATA_DIR")
        return cls(
            data_dir=Path(data_dir).expanduser().resolve() if data_dir else cls.data_dir,
            host=os.environ.get("ADS_HOST", cls.host),
            port=int(os.environ.get("ADS_PORT", cls.port)),
            ollama_base_url=os.environ.get("ADS_OLLAMA_URL", cls.ollama_base_url).rstrip("/"),
            ollama_timeout=float(os.environ.get("ADS_OLLAMA_TIMEOUT", cls.ollama_timeout)),
            comfyui_base_url=os.environ.get(
                "ADS_COMFYUI_URL", cls.comfyui_base_url
            ).rstrip("/"),
            voicestudio_base_url=os.environ.get(
                "ADS_VOICESTUDIO_URL", cls.voicestudio_base_url
            ).rstrip("/"),
            voicestudio_cli=os.environ.get(
                "ADS_VOICESTUDIO_CLI", cls.voicestudio_cli
            ),
            max_upload_mb=int(os.environ.get("ADS_MAX_UPLOAD_MB", cls.max_upload_mb)),
            batch_workers=max(
                1, min(8, int(os.environ.get("ADS_BATCH_WORKERS", cls.batch_workers)))
            ),
            openai_api_key=os.environ.get("OPENAI_API_KEY", cls.openai_api_key).strip(),
            openai_base_url=os.environ.get("OPENAI_BASE_URL", cls.openai_base_url).rstrip("/"),
            openai_model=os.environ.get("OPENAI_MODEL", cls.openai_model).strip(),
            gemini_api_key=os.environ.get("GEMINI_API_KEY", cls.gemini_api_key).strip(),
            gemini_base_url=os.environ.get(
                "GEMINI_BASE_URL", cls.gemini_base_url
            ).rstrip("/"),
            gemini_model=os.environ.get("GEMINI_MODEL", cls.gemini_model).strip(),
            cloud_timeout=float(os.environ.get("ADS_CLOUD_TIMEOUT", cls.cloud_timeout)),
        )
