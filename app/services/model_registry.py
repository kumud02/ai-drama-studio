"""Central model registry.

The UI renders whatever this module returns; model choices are not hardcoded in
the browser. Entries that this app cannot actually invoke are marked
``not_integrated`` and never appear as usable, even when their download size is
known from a vendor announcement.

Installed/available detection is read-only and uses the same local checks the
generation providers already use. Sizes marked ``size_is_estimate`` are vendor
reference values, not verified downloads from this app.
"""

from __future__ import annotations

import shutil
from dataclasses import asdict, dataclass
from pathlib import Path

from ..config import Settings
from . import (
    drawthings_service,
    hardware_service,
    image_service,
    lipsync_service,
    ollama_service,
    video_service,
)

GB = 1024**3


@dataclass(frozen=True)
class ModelSpec:
    id: str
    name: str
    category: str
    provider: str
    version: str = ""
    runtime_model: str = ""
    tier: str = "standard"
    quality: str = "standard"
    download_bytes: int = 0
    installed_bytes: int = 0
    min_ram_gb: int = 0
    recommended_ram_gb: int = 0
    min_free_bytes: int = 0
    dependencies: tuple[str, ...] = ()
    runtime: str = ""
    hardware: tuple[str, ...] = ("Apple Silicon",)
    max_resolution: str = ""
    max_clip_seconds: float = 0.0
    source: str = ""
    integration: str = "integrated"
    installed: bool = False
    size_is_estimate: bool = False
    capabilities: tuple[str, ...] = ()
    setup: tuple[str, ...] = ()
    notes: str = ""

    def as_dict(self) -> dict:
        return asdict(self)


def _gb(value: float) -> int:
    return int(round(value * GB))


def _ollama(settings: Settings) -> ModelSpec:
    try:
        info = ollama_service.status(settings)
    except Exception:  # noqa: BLE001 - registry must still render
        info = {"available": False, "detail": "Ollama status unavailable", "version": ""}
    installed = bool(info.get("available"))
    return ModelSpec(
        id="ollama",
        name="Ollama · local story models",
        category="text",
        provider="ollama",
        version=str(info.get("version") or "local"),
        tier="compact",
        quality="standard",
        min_ram_gb=8,
        recommended_ram_gb=16,
        min_free_bytes=_gb(1),
        dependencies=("Ollama app", "A completion model pulled with ollama pull"),
        runtime="Ollama HTTP API",
        max_resolution="",
        source="https://ollama.com/library",
        installed=installed,
        capabilities=("chat", "story", "script"),
        setup=("Install Ollama", "Pull a completion model (ollama pull <model>)"),
        notes=str(info.get("detail") or ""),
    )


def _cloud_text(settings: Settings, provider: str, name: str) -> ModelSpec:
    key = settings.openai_api_key if provider == "openai" else settings.gemini_api_key
    return ModelSpec(
        id=provider,
        name=name,
        category="text",
        provider=provider,
        tier="standard",
        quality="high",
        min_ram_gb=4,
        recommended_ram_gb=8,
        dependencies=("API key in .env", "Internet access"),
        runtime="HTTPS API",
        source="https://platform.openai.com" if provider == "openai" else "https://aistudio.google.com",
        installed=bool(key),
        capabilities=("chat", "story", "script"),
        setup=(f"Set {provider.upper()}_API_KEY in .env", "Restart the app"),
        notes="Runs in the cloud; project text leaves this Mac when selected.",
    )


def _drawthings_models() -> list[ModelSpec]:
    try:
        models = drawthings_service.complete_models()
    except Exception:  # noqa: BLE001 - a missing folder means no local models
        models = []
    cli = bool(drawthings_service.cli_path())
    try:
        default_model = str(image_service.drawthings_status().get("default_model") or "")
    except Exception:  # noqa: BLE001 - the picker still works without a preferred model
        default_model = ""
    specs: list[ModelSpec] = []
    for model in models:
        identifier = str(model.get("id") or "")
        stem = identifier.removesuffix(".ckpt")
        size = int(
            float(model.get("weights_mb") or model.get("size_mb") or 0) * 1024 * 1024
        )
        specs.append(
            ModelSpec(
                id=f"draw-things:{stem}",
                name=f"Draw Things · {model.get('name') or stem}",
                category="image",
                provider="draw-things",
                version=stem,
                runtime_model=identifier,
                tier="compact",
                quality="high" if identifier == default_model else "standard",
                installed_bytes=size,
                min_ram_gb=8,
                recommended_ram_gb=16,
                dependencies=("Draw Things app", "draw-things-cli"),
                runtime="draw-things-cli",
                max_resolution="2048 px per side",
                capabilities=("scene", "character_reference", "image_reference"),
                setup=("Install Draw Things and draw-things-cli", "Download this model in Draw Things"),
                installed=cli,
                notes=(
                    "Stored by Draw Things; the app detects it but never downloads "
                    "or deletes it."
                ),
            )
        )
    if not specs:
        specs.append(
            ModelSpec(
                id="draw-things",
                name="Draw Things · no downloaded model found",
                category="image",
                provider="draw-things",
                tier="compact",
                quality="standard",
                min_ram_gb=8,
                recommended_ram_gb=16,
                dependencies=("Draw Things app", "draw-things-cli", "A downloaded model"),
                runtime="draw-things-cli",
                capabilities=("scene", "character_reference", "image_reference"),
                setup=(
                    "Install Draw Things from the App Store",
                    "brew install draw-things-cli",
                    "Download a model inside Draw Things",
                ),
                notes="No usable Draw Things model was found on this Mac.",
            )
        )
    return specs


def _image_models(settings: Settings) -> list[ModelSpec]:
    specs = _drawthings_models()
    try:
        comfy = image_service.comfyui_status(settings)
    except Exception:  # noqa: BLE001
        comfy = {"available": False, "detail": "ComfyUI status unavailable"}
    specs.append(
        ModelSpec(
            id="comfyui",
            name="ComfyUI · local server",
            category="image",
            provider="comfyui",
            version=str(comfy.get("version") or "local"),
            tier="standard",
            quality="high",
            min_ram_gb=16,
            recommended_ram_gb=24,
            dependencies=("A running ComfyUI server", "An image checkpoint in ComfyUI"),
            runtime="ComfyUI HTTP API",
            max_resolution="1280 px long side",
            capabilities=("scene",),
            setup=("Start ComfyUI", "Install an image checkpoint in ComfyUI"),
            installed=bool(comfy.get("available")),
            notes=str(comfy.get("detail") or ""),
        )
    )
    specs.append(
        ModelSpec(
            id="mock-image",
            name="Mock image (FFmpeg gradient)",
            category="image",
            provider="mock",
            tier="lightweight",
            quality="lightweight",
            min_ram_gb=0,
            dependencies=("FFmpeg",),
            runtime="FFmpeg",
            max_resolution="project frame",
            capabilities=("scene",),
            installed=bool(shutil.which("ffmpeg")),
            notes="Placeholder used to build the pipeline; not a real image model.",
        )
    )
    specs.append(
        ModelSpec(
            id="flux-3-klein",
            name="FLUX.3 [klein] (reference profile)",
            category="image",
            provider="flux",
            version="3 klein",
            tier="lightweight",
            quality="standard",
            download_bytes=_gb(5.3),
            min_ram_gb=8,
            recommended_ram_gb=16,
            min_free_bytes=_gb(1),
            dependencies=("A supported FLUX runtime (not verified here)",),
            runtime="unknown",
            max_resolution="1024 × 1024",
            source="",
            integration="not_integrated",
            size_is_estimate=True,
            capabilities=("scene", "character_reference", "image_reference"),
            notes=(
                "5.3 GB is a reference package size from the vendor, not a verified "
                "download. No supported integration is available yet."
            ),
        )
    )
    specs.append(
        ModelSpec(
            id="minimax-h3-image",
            name="MiniMax-H3-Image",
            category="image",
            provider="minimax",
            tier="standard",
            quality="high",
            min_ram_gb=16,
            recommended_ram_gb=24,
            runtime="unknown",
            source="",
            integration="not_integrated",
            capabilities=("scene", "image_reference"),
            notes="No supported local or external integration is verified; not usable.",
        )
    )
    specs.append(
        ModelSpec(
            id="ming-image-0.2",
            name="Ming-Image 0.2 · design",
            category="image",
            provider="ming",
            tier="standard",
            quality="standard",
            min_ram_gb=16,
            recommended_ram_gb=24,
            runtime="unknown",
            source="",
            integration="not_integrated",
            capabilities=(
                "poster",
                "thumbnail",
                "text_in_image",
                "typography",
                "transparent",
                "title_card",
            ),
            notes=(
                "Design/typography model catalogued for posters, title cards and "
                "transparent PNGs. No supported integration is available yet."
            ),
        )
    )
    return specs


HAILUO_TIERS = (
    ("full", "Hailuo H3 · Full Quality", 75.4, "high", ("Phosphene 5.0.98 runtime",), 48),
    ("compact", "Hailuo H3 · Compact", 38.6, "standard", (), 24),
    ("smallest", "Hailuo H3 · Smallest", 29.7, "compact", (), 16),
    ("smallest-ltx", "Hailuo H3 · Smallest + LTX-2.5", 23.0, "compact", ("LTX-2.5",), 16),
)


def _video_models(settings: Settings) -> list[ModelSpec]:
    try:
        statuses = {item["id"]: item for item in video_service.providers(settings)}
    except Exception:  # noqa: BLE001
        statuses = {}
    ltx = statuses.get("ltx-video", {})
    wan = statuses.get("wan-2.1", {})
    ltx_size = hardware_service.size_of(video_service.ltx_checkpoint())
    specs = [
        ModelSpec(
            id="ltx-video",
            name="LTX-Video 0.9.6 · 2B distilled",
            category="video",
            provider="ltx-video",
            version="0.9.6-distilled",
            tier="standard",
            quality="high",
            installed_bytes=ltx_size,
            min_ram_gb=16,
            recommended_ram_gb=24,
            dependencies=("LTX-Video checkout", "Its Python environment", "2B distilled checkpoint"),
            runtime="Apple Metal (MPS)",
            max_resolution="1024 × 576 (5 s) on 24 GB+; 576 long side on 16 GB",
            max_clip_seconds=5.0,
            capabilities=(
                "image_to_video",
                "first_frame",
                "resolution_controls",
                "frame_controls",
            ),
            installed=bool(ltx.get("available")),
            setup=(
                "Clone the LTX-Video checkout",
                "Create its .venv and install the requirements",
                "Download the 2B distilled checkpoint",
            ),
            notes=str(ltx.get("detail") or ""),
        ),
        ModelSpec(
            id="wan-2.1",
            name="Wan 2.1 · local (experimental)",
            category="video",
            provider="wan-2.1",
            version=str(wan.get("mode") or "2.1"),
            tier="standard",
            quality="standard",
            min_ram_gb=16,
            recommended_ram_gb=32,
            dependencies=("Wan 2.1 checkout", "Its Python environment", "Checkpoint weights"),
            runtime="Apple Metal (MPS)",
            max_resolution="576 long side",
            max_clip_seconds=5.0,
            capabilities=("text_to_video", "image_to_video", "first_frame"),
            installed=bool(wan.get("available")),
            setup=("Clone the Wan 2.1 checkout", "Install its environment", "Download the checkpoint"),
            notes=str(wan.get("detail") or ""),
        ),
        ModelSpec(
            id="mock-clip",
            name="Mock clip (FFmpeg still image)",
            category="video",
            provider="mock",
            tier="lightweight",
            quality="lightweight",
            min_ram_gb=0,
            dependencies=("FFmpeg",),
            runtime="FFmpeg",
            max_resolution="project frame",
            max_clip_seconds=10.0,
            capabilities=("image_to_video",),
            installed=bool(shutil.which("ffmpeg")),
            notes="Holds an approved image for the scene duration; not real motion.",
        ),
    ]
    for key, name, size_gb, quality, deps, ram in HAILUO_TIERS:
        specs.append(
            ModelSpec(
                id=f"hailuo-h3-{key}",
                name=name,
                category="video",
                provider="hailuo",
                version="H3",
                tier="high" if key == "full" else "compact",
                quality=quality,
                download_bytes=_gb(size_gb),
                min_ram_gb=ram,
                recommended_ram_gb=max(16, ram),
                dependencies=deps or ("None beyond the package",),
                runtime="Not verified",
                source="",
                integration="not_integrated",
                size_is_estimate=True,
                capabilities=(),
                notes=(
                    "Reference tier from the Phosphene 5.0.98 update. Legal "
                    "availability, runtime, Apple Silicon support and independent "
                    "invocation are not verified, so this app cannot use it."
                ),
            )
        )
    return specs


def _audio_models(settings: Settings) -> list[ModelSpec]:
    try:
        lipsync = {item["id"]: item for item in lipsync_service.providers()}
    except Exception:  # noqa: BLE001
        lipsync = {}
    wav2lip = lipsync.get("wav2lip", {})
    ffmpeg = bool(shutil.which("ffmpeg"))
    return [
        ModelSpec(
            id="voicestudio",
            name="VoiceStudio · local TTS",
            category="audio",
            provider="voicestudio",
            tier="standard",
            quality="high",
            min_ram_gb=8,
            recommended_ram_gb=16,
            dependencies=("VoiceStudio app", "Its local backend"),
            runtime="VoiceStudio HTTP API",
            capabilities=("tts", "voice_design", "voice_clone", "emotion"),
            installed=Path(settings.voicestudio_cli).is_file(),
            setup=("Install VoiceStudio", "Start it once so the backend is available"),
            notes=str(settings.voicestudio_base_url),
        ),
        ModelSpec(
            id="macos-say",
            name="macOS say",
            category="audio",
            provider="macos-say",
            tier="lightweight",
            quality="lightweight",
            min_ram_gb=0,
            dependencies=("macOS",),
            runtime="macOS say",
            capabilities=("tts",),
            installed=bool(shutil.which("say")),
            notes="No Nepali voice on this Mac; narration only.",
        ),
        ModelSpec(
            id="mock-voice",
            name="Mock voice (silent WAV)",
            category="audio",
            provider="mock",
            tier="lightweight",
            quality="lightweight",
            dependencies=("FFmpeg",),
            runtime="FFmpeg",
            capabilities=("tts",),
            installed=ffmpeg,
            notes="Silent timing track for pipeline tests.",
        ),
        ModelSpec(
            id="wav2lip",
            name="Wav2Lip · local lip sync",
            category="lipsync",
            provider="wav2lip",
            tier="compact",
            quality="standard",
            min_ram_gb=8,
            recommended_ram_gb=16,
            dependencies=("Wav2Lip checkout", "Checkpoints"),
            runtime="Python",
            capabilities=("lipsync",),
            installed=bool(wav2lip.get("available")),
            setup=("Clone Wav2Lip", "Download its checkpoints"),
            notes=str(wav2lip.get("detail") or ""),
        ),
        ModelSpec(
            id="pad-synth",
            name="Pad synth · local music and SFX",
            category="music",
            provider="pad-synth",
            tier="lightweight",
            quality="lightweight",
            dependencies=("FFmpeg",),
            runtime="FFmpeg",
            capabilities=("music", "sfx"),
            installed=ffmpeg,
            notes="Synthesised placeholder bed and effects.",
        ),
        ModelSpec(
            id="ffmpeg-scale",
            name="FFmpeg scale · upscaling",
            category="upscale",
            provider="ffmpeg",
            tier="lightweight",
            quality="standard",
            dependencies=("FFmpeg",),
            runtime="FFmpeg",
            capabilities=("upscale",),
            installed=ffmpeg,
            notes="Scales renders to the project frame.",
        ),
    ]


def list_models(settings: Settings) -> list[ModelSpec]:
    """Every catalogued model, with local detection applied."""
    return [
        _ollama(settings),
        _cloud_text(settings, "openai", "OpenAI · cloud story model"),
        _cloud_text(settings, "gemini", "Google Gemini · cloud story model"),
        *_image_models(settings),
        *_video_models(settings),
        *_audio_models(settings),
    ]


def by_id(settings: Settings, model_id: str) -> ModelSpec | None:
    return next((spec for spec in list_models(settings) if spec.id == model_id), None)
