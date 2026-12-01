"""Draw Things provider.

Verified on this Mac (2026-11-29) — see docs/draw-things-integration.md:

    Draw Things 26.1123.0 (bundle 261123.0), macOS 26.6.2 (Apple Silicon, 16 GB)
    App: /Applications/Draw Things.app
    Models: ~/Library/Containers/com.liuliu.draw-things/Data/Documents/Models

Draw Things' only documented programmatic interface is its **gRPC API server**
(Settings -> Advanced -> API Server; default port 7859, TLS on), whose request
body is a FlatBuffer-encoded `GenerationConfiguration`. The official
`draw-things-cli` exists but is not installed here and builds from source.

This build therefore ships the *manual handoff* mode: the app prepares and
copies the prompt/settings, the user generates in Draw Things, and imports the
result. `status()` reports the app, whether the API server is listening and
whether the CLI is on PATH, so switching to automation later is a visible,
honest change rather than a hidden one.
"""

from __future__ import annotations

import plistlib
import shutil
import socket
import subprocess
import time
from pathlib import Path

APP_PATH = Path("/Applications/Draw Things.app")
DEFAULT_MODELS_DIR = (
    Path.home()
    / "Library/Containers/com.liuliu.draw-things/Data/Documents/Models"
)
API_PORTS = (7859, 7860)
# Textual inversions / VAEs live beside the models but are not base models.
_NON_BASE_MARKERS = ("_ti_f16", "_vae_", "_inpaint", ".json", ".txt")

MIN_DIMENSION = 256
MAX_DIMENSION = 2048  # 1080x1920 (9:16) must fit
MAX_COUNT = 2

MANUAL_INSTRUCTIONS = (
    "1. Open Draw Things and pick a model in its own model picker.\n"
    "2. Paste the prompt (the Copy button puts the prompt and settings on the clipboard).\n"
    "3. Match the canvas, steps, guidance, seed and sampler shown in the settings sheet.\n"
    "4. Generate, then export or save the image.\n"
    "5. Import it here with 'Import image'."
)

# What Draw Things needs for one image, in the phases this project uses.
TARGETS = {
    "character": "Character portrait / reference sheet",
    "scene": "Scene still for the storyboard",
    "location": "Location / set design",
    "prop": "Prop or costume detail",
    "other": "Free-form concept art",
}

# Ranges Draw Things accepts for the settings this app offers. Anything outside
# them is rejected before a job is created rather than handed to the user.
ADVANCED_LIMITS = {
    "steps": (1, 150),
    "guidance": (0.0, 30.0),
    "seed": (-1, 2**31 - 1),
}


def app_version(app_path: Path = APP_PATH) -> str | None:
    info = app_path / "Contents" / "Info.plist"
    try:
        with info.open("rb") as handle:
            data = plistlib.load(handle)
    except (OSError, plistlib.InvalidFileException, ValueError):
        return None
    return data.get("CFBundleShortVersionString")


def is_running() -> bool:
    """Fixed pattern, no user text: is the Draw Things binary in the process list?"""
    result = subprocess.run(
        ["pgrep", "-f", "/Applications/Draw Things.app/Contents/MacOS/DrawThings"],
        capture_output=True,
        text=True,
        check=False,
    )
    return result.returncode == 0


def api_listener(ports: tuple[int, ...] = API_PORTS) -> int | None:
    for port in ports:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.settimeout(0.4)
            if sock.connect_ex(("127.0.0.1", port)) == 0:
                return port
    return None


def cli_path() -> str | None:
    return shutil.which("draw-things-cli")


def installed_models(models_dir: Path | None = None) -> list[dict]:
    """Base model files Draw Things has on disk (informational; not selectable here)."""
    directory = models_dir or DEFAULT_MODELS_DIR
    if not directory.is_dir():
        return []
    models: list[dict] = []
    for path in sorted(directory.iterdir()):
        if not path.is_file() or path.suffix.lower() != ".ckpt":
            continue
        if any(marker in path.name for marker in _NON_BASE_MARKERS):
            continue
        models.append(
            {
                "id": path.name,
                "name": path.stem,
                "size_mb": round(path.stat().st_size / (1024 * 1024), 1),
            }
        )
    return models


def complete_models(models_dir: Path | None = None) -> list[dict]:
    """Models whose weights are fully downloaded and that can draw an image.

    Draw Things stores the small `.ckpt` header next to a `<name>-tensordata`
    file that holds the weights; a model without it is still downloading. A
    vision-language instruct model (`*_vl_*`) can be downloaded too, but it is
    not an image model, so it is left out of the picker.
    """
    directory = models_dir or DEFAULT_MODELS_DIR
    ready: list[dict] = []
    for model in installed_models(directory):
        path = directory / model["id"]
        weights = path.with_name(path.name + "-tensordata")
        if not weights.is_file() or weights.stat().st_size < 50 * 1024 * 1024:
            continue
        if "_vl_" in path.name:
            continue
        ready.append(
            {
                **model,
                "weights_mb": round(weights.stat().st_size / (1024 * 1024), 1),
                "complete": True,
            }
        )
    return ready


_cli_models_cache: tuple[float, list[dict]] | None = None
_CLI_CACHE_SECONDS = 30.0


def cli_models(timeout: float = 20.0) -> list[dict]:
    """Models the CLI reports as downloaded text-to-image models.

    The CLI's own catalogue is authoritative: it leaves out text encoders
    (qwen_3_4b), VAEs and unfinished downloads that a folder scan would pick up.
    Lightweight FLUX models are listed first so they become the default.
    """
    global _cli_models_cache
    now = time.monotonic()
    if _cli_models_cache and now - _cli_models_cache[0] < _CLI_CACHE_SECONDS:
        return _cli_models_cache[1]
    cli = cli_path()
    if not cli:
        return []
    try:
        result = subprocess.run(
            [cli, "models", "list", "--downloaded-only"],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return []
    if result.returncode != 0:
        return []
    known = {model["id"]: model for model in complete_models()}
    models: list[dict] = []
    for line in result.stdout.splitlines():
        parts = line.split()
        if parts and parts[0].endswith(".ckpt") and "yes" in parts:
            models.append(
                known.get(parts[0])
                or {"id": parts[0], "name": parts[0][: -len(".ckpt")], "size_mb": 0.0}
            )
    models.sort(key=lambda model: (not model["id"].startswith("flux"), model["id"]))
    _cli_models_cache = (now, models)
    return models


def status(app_path: Path = APP_PATH, models_dir: Path | None = None) -> dict:
    version = app_version(app_path)
    installed = version is not None
    port = api_listener()
    cli = cli_path()
    # An explicit folder (tests, another install) is scanned directly; the CLI's
    # own catalogue is only trusted for the real Draw Things folder.
    if models_dir is not None:
        models = complete_models(models_dir)
    elif installed and cli:
        models = cli_models()
    else:
        models = complete_models() if installed else []
    # The official CLI talks to Draw Things' own inference stack, so no app window
    # or gRPC server is needed; only a missing CLI falls back to manual handoff.
    automatic = bool(cli and models)

    if not installed:
        detail = (
            "Draw Things is not installed at /Applications/Draw Things.app. "
            "Install it from the Mac App Store, or use another image provider."
        )
        mode = "missing"
    elif automatic:
        mode = "cli"
        names = ", ".join(model["name"] for model in models)
        detail = (
            f"Draw Things {version} generates automatically through draw-things-cli "
            f"with {names}. No app window or API server needed."
        )
    elif is_running():
        mode = "manual-handoff"
        detail = (
            f"Draw Things {version} is running. Install draw-things-cli to generate "
            "automatically, or copy the prompt and settings into the app."
        )
    else:
        mode = "manual-handoff"
        detail = (
            "Draw Things is installed but not running and draw-things-cli is not "
            "installed, so prompts are prepared for manual handoff."
        )
        if port:
            detail += f" (An API listener answers on 127.0.0.1:{port}.)"

    return {
        "id": "draw-things",
        "name": "Draw Things",
        "installed": installed,
        "version": version,
        "running": is_running() if installed else False,
        "api_port": port,
        "cli": cli,
        "available": installed,
        "mode": mode,
        "capabilities": {
            "text_to_image": automatic,
            "negative_prompt": True,
            "progress": False,
            "model_listing": automatic,
            "manual_import": True,
        },
        "models": models,
        "default_model": models[0]["id"] if models else "",
        "models_note": (
            "Downloaded models the CLI can draw with; pick one in the image engine row."
            if automatic
            else "Model files found in Draw Things' folder. Pick the model inside Draw "
            "Things itself; this app cannot select it remotely."
        ),
        "instructions": MANUAL_INSTRUCTIONS,
        "detail": detail,
    }


def validate_size(width: int, height: int) -> None:
    """Draw Things rounds internally, so only a sane range is enforced here."""
    for label, value in (("width", width), ("height", height)):
        if not MIN_DIMENSION <= value <= MAX_DIMENSION:
            raise ValueError(
                f"{label} must be between {MIN_DIMENSION} and {MAX_DIMENSION} pixels."
            )


def validate_advanced(
    *, steps: int, guidance: float, seed: int, count: int
) -> None:
    for value, (low, high), label in (
        (steps, ADVANCED_LIMITS["steps"], "steps"),
        (guidance, ADVANCED_LIMITS["guidance"], "guidance"),
        (seed, ADVANCED_LIMITS["seed"], "seed"),
        (count, (1, MAX_COUNT), "count"),
    ):
        if not low <= value <= high:
            raise ValueError(f"{label} must be between {low} and {high}.")


def settings_sheet(
    *,
    width: int,
    height: int,
    count: int,
    steps: int,
    guidance: float,
    seed: int,
    sampler: str = "",
    model: str = "",
) -> list[dict]:
    """The settings the user mirrors in Draw Things (and a future gRPC call)."""
    return [
        {"label": "Model", "value": model or "choose inside Draw Things"},
        {"label": "Canvas", "value": f"{width} × {height}"},
        {"label": "Images", "value": str(count)},
        {"label": "Steps", "value": str(steps)},
        {"label": "Guidance (CFG)", "value": f"{guidance:g}"},
        {"label": "Seed", "value": "random" if seed < 0 else str(seed)},
        {"label": "Sampler", "value": sampler or "Draw Things default"},
    ]


def clipboard_text(
    prompt: str, negative_prompt: str = "", settings: list[dict] | None = None
) -> str:
    """What the Copy button puts on the clipboard."""
    text = prompt.strip()
    if negative_prompt.strip():
        text += "\n\nNegative prompt: " + negative_prompt.strip()
    if settings:
        text += "\n\nSettings:\n" + "\n".join(
            f"{item['label']}: {item['value']}" for item in settings
        )
    return text
