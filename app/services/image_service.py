"""Image providers.

`mock` is the default: it paints a coloured placeholder with FFmpeg so the whole
workflow works without a model.

`comfyui` drives a local ComfyUI server with the Z-Image Turbo graph taken from
ComfyUI's own `image_z_image_turbo` template:

    UNETLoader(z_image_turbo_bf16) -> ModelSamplingAuraFlow(shift 3) -> KSampler
    CLIPLoader(qwen_3_4b, type=lumina2) -> CLIPTextEncode
    VAELoader(ae) -> VAEDecode -> SaveImage
    8 steps, cfg 1.0, res_multistep / simple, EmptySD3LatentImage

Nothing leaves the machine: the only HTTP calls are to the ComfyUI URL in the
settings (loopback by default).
"""

from __future__ import annotations

import colorsys
import hashlib
import json
import os
import random
import subprocess
import time
import uuid
from pathlib import Path

import httpx

from ..config import Settings
from . import drawthings_service, ffmpeg_service, job_service

DEFAULT_CHECKPOINT = os.environ.get(
    "ADS_COMFYUI_CHECKPOINT", "sd_xl_turbo_1.0_fp16.safetensors"
)
DEFAULT_UNET = "z_image_turbo_bf16.safetensors"
DEFAULT_CLIP = "qwen_3_4b.safetensors"
DEFAULT_VAE = "ae.safetensors"

STEPS = 8
CFG = 1.0
SHIFT = 3.0
GENERATION_TIMEOUT = 1200.0  # 20 minutes: bf16 Z-Image on a 16 GB Mac is slow
DRAWTHINGS_TIMEOUT = 1800.0  # first CLI run loads the weights and compiles Metal kernels
POLL_SECONDS = 1.0
_MODEL_CACHE_SECONDS = 15.0
_model_cache: dict[str, tuple[float, dict]] = {}


class ProviderUnavailable(RuntimeError):
    """The requested local engine is missing, unreachable or not wired up."""


def _hex_colour(hue: float, saturation: float, value: float) -> str:
    red, green, blue = colorsys.hsv_to_rgb(hue % 1.0, saturation, value)
    return f"0x{int(red * 255):02x}{int(green * 255):02x}{int(blue * 255):02x}"


def mock_status() -> dict:
    available = bool(ffmpeg_service.binary("ffmpeg"))
    return {
        "id": "mock",
        "name": "Mock placeholder (FFmpeg)",
        "available": available,
        "default": False,
        "models": [],
        "detail": (
            "Coloured placeholder used only when no real image engine is available."
            if available
            else "FFmpeg is required for the mock image provider."
        ),
    }


def drawthings_status() -> dict:
    """Draw Things as a real, automatic engine through its official CLI."""
    status = drawthings_service.status()
    models = [
        {"id": model["id"], "name": model["name"], "engine": "draw-things"}
        for model in status.get("models", [])
    ]
    available = bool(status.get("cli") and models)
    return {
        "id": "draw-things",
        "name": "Draw Things" + (f" · {models[0]['name']}" if models else ""),
        "available": available,
        "default": available,
        "mode": "cli" if available else status.get("mode", "manual-handoff"),
        "models": models,
        "default_model": models[0]["id"] if models else "",
        "cli": status.get("cli"),
        "detail": status["detail"],
    }


def _comfy_models(settings: Settings) -> dict:
    """Which Z-Image files the running server can actually see (cached briefly)."""
    url = settings.comfyui_base_url.rstrip("/")
    cached = _model_cache.get(url)
    if cached and time.monotonic() - cached[0] < _MODEL_CACHE_SECONDS:
        return cached[1]

    with httpx.Client(timeout=6.0) as client:
        unet_info = client.get(f"{url}/object_info/UNETLoader")
        unet_info.raise_for_status()
        vae_info = client.get(f"{url}/object_info/VAELoader")
        vae_info.raise_for_status()
        clip_info = client.get(f"{url}/object_info/CLIPLoader")
        clip_info.raise_for_status()
        ckpt_info = client.get(f"{url}/object_info/CheckpointLoaderSimple")
        ckpt_info.raise_for_status()

    models = {
        "unets": unet_info.json()["UNETLoader"]["input"]["required"]["unet_name"][0],
        "vaes": vae_info.json()["VAELoader"]["input"]["required"]["vae_name"][0],
        "clips": clip_info.json()["CLIPLoader"]["input"]["required"]["clip_name"][0],
        "checkpoints": ckpt_info.json()["CheckpointLoaderSimple"]["input"]["required"][
            "ckpt_name"
        ][0],
    }
    _model_cache[url] = (time.monotonic(), models)
    return models


def comfyui_status(settings: Settings) -> dict:
    url = settings.comfyui_base_url.rstrip("/")
    info = {
        "id": "comfyui",
        "name": "ComfyUI (Z-Image Turbo)",
        "available": False,
        "default": False,
        "base_url": url,
        "models": {},
        "detail": (
            f"ComfyUI is not running on {url}. Start it to use a real image model; "
            "the mock provider works now."
        ),
    }
    try:
        with httpx.Client(timeout=1.5) as client:
            response = client.get(f"{url}/system_stats")
            response.raise_for_status()
        system = (response.json() or {}).get("system", {})
        version = system.get("comfyui_version") or "running"
    except Exception:  # noqa: BLE001 - detection only
        return info

    try:
        models = _comfy_models(settings)
    except Exception:  # noqa: BLE001 - server up but model listing failed
        info["detail"] = f"ComfyUI {version} at {url}, but its model list could not be read."
        return info

    missing = [
        name
        for name, present in (
            (DEFAULT_UNET, DEFAULT_UNET in models["unets"]),
            (DEFAULT_CLIP, DEFAULT_CLIP in models["clips"]),
            (DEFAULT_VAE, DEFAULT_VAE in models["vaes"]),
        )
        if not present
    ]
    choices = []
    for checkpoint in models["checkpoints"]:
        choices.append(
            {
                "id": checkpoint,
                "name": f"{checkpoint} (checkpoint, 4 steps, fast draft)",
                "engine": "checkpoint",
            }
        )
    if not missing:
        choices.append(
            {
                "id": DEFAULT_UNET,
                "name": "Z-Image Turbo (bf16, 8 steps, needs ~16 GB free)",
                "engine": "z-image",
            }
        )
    # A fast checkpoint is the default here; bf16 Z-Image pages heavily on a
    # 16 GB Mac. ADS_COMFYUI_ENGINE=z-image flips the order.
    preferred = os.environ.get("ADS_COMFYUI_ENGINE", "checkpoint").strip().lower()
    if preferred == "z-image":
        choices.sort(key=lambda item: item["engine"] != "z-image")
    info["models"] = choices
    if not choices:
        info["detail"] = (
            f"ComfyUI {version} at {url}, but it has no usable image model: Z-Image is "
            "missing " + ", ".join(missing) + f" and so is {DEFAULT_CHECKPOINT}."
        )
        return info

    chosen = choices[0]
    info.update(
        available=True,
        mode=chosen["engine"],
        model=chosen["id"],
        default_model=chosen["id"],
        name=f"ComfyUI · {chosen['name']}",
        detail=f"ComfyUI {version} at {url} · {chosen['name']}",
    )
    return info


def providers(settings: Settings) -> list[dict]:
    """Real engines first: Draw Things, then ComfyUI; the mock is last."""
    return [drawthings_status(), comfyui_status(settings), mock_status()]


def _save_prompt(path: Path, prompt: str) -> str:
    """Write the exact prompt next to the image, for every provider."""
    sidecar = path.with_suffix(".prompt.txt")
    sidecar.write_text(prompt.strip() + "\n", encoding="utf-8")
    return sidecar.name


def sdxl_img2img_workflow(
    *,
    prompt: str,
    image_name: str,
    width: int,
    height: int,
    seed: int,
    checkpoint: str,
    strength: float = 0.4,
    steps: int = 20,
    cfg: float = 6.0,
) -> dict:
    """SDXL refinement graph: the approved frame, re-denoised from strength.

    `strength` is KSampler's `denoise`: 0.2 polishes details and lighting, 0.6
    repaints freely. No EmptyLatentImage: the latent comes from the source image,
    which is what makes this a refinement and not a redraw.
    """
    return {
        "1": {
            "class_type": "CheckpointLoaderSimple",
            "inputs": {"ckpt_name": checkpoint},
        },
        "2": {
            "class_type": "CLIPTextEncode",
            "inputs": {"clip": ["1", 1], "text": prompt},
        },
        "3": {
            "class_type": "CLIPTextEncode",
            "inputs": {
                "clip": ["1", 1],
                "text": "blurry, low quality, plastic, flat lighting, cartoon, watermark",
            },
        },
        "4": {
            "class_type": "LoadImage",
            "inputs": {"image": image_name},
        },
        "5": {
            "class_type": "VAEEncode",
            "inputs": {"pixels": ["4", 0], "vae": ["1", 2]},
        },
        "6": {
            "class_type": "KSampler",
            "inputs": {
                "model": ["1", 0],
                "positive": ["2", 0],
                "negative": ["3", 0],
                "latent_image": ["5", 0],
                "seed": seed,
                "steps": steps,
                "cfg": cfg,
                "sampler_name": "dpmpp_2m",
                "scheduler": "karras",
                "denoise": round(float(strength), 3),
            },
        },
        "7": {
            "class_type": "VAEDecode",
            "inputs": {"samples": ["6", 0], "vae": ["1", 2]},
        },
        "8": {
            "class_type": "SaveImage",
            "inputs": {"images": ["7", 0], "filename_prefix": "ads-refine"},
        },
    }


def generate(
    settings: Settings,
    provider: str,
    *,
    out_path: Path,
    width: int,
    height: int,
    seed_text: str,
    prompt: str = "",
    model: str = "",
    reference_images: list[Path] | None = None,
) -> dict:
    """Generate one image. `model` picks the engine's model; empty means default.

    `reference_images` are identity references (character sheets). Draw Things
    takes them as image references so the same face, age and outfit carry into
    every scene; engines without reference support ignore them.
    """
    text = prompt.strip() or seed_text
    if provider == "mock":
        return _generate_mock(out_path, width, height, seed_text)
    if provider == "draw-things":
        return _generate_drawthings_cli(
            out_path,
            width=width,
            height=height,
            prompt=text,
            model=model,
            reference_images=reference_images,
        )
    if provider == "comfyui":
        return _generate_comfyui(
            settings, out_path, width=width, height=height, prompt=text, model=model
        )
    raise ProviderUnavailable(f"Unknown image provider: {provider}")


def _generate_mock(out_path: Path, width: int, height: int, seed_text: str) -> dict:
    digest = hashlib.sha256(seed_text.encode("utf-8")).digest()
    hue = digest[0] / 255.0
    top = _hex_colour(hue, 0.55, 0.16)
    bottom = _hex_colour(hue + 0.10, 0.45, 0.62)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    ffmpeg_service.run(
        [
            "-y",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            f"gradients=s={width}x{height}:c0={top}:c1={bottom}:d=1",
            "-frames:v",
            "1",
            str(out_path),
        ]
    )
    info = ffmpeg_service.probe(out_path)
    return {"width": info["width"], "height": info["height"], "provider": "mock"}


# --------------------------------------------------------------------------- #
# Draw Things (official CLI)
# --------------------------------------------------------------------------- #


def _drawthings_size(width: int, height: int) -> tuple[int, int]:
    """The CLI requires multiples of 64; crop back to the exact frame after."""

    def snap(value: int) -> int:
        return max(256, int(round(value / 64)) * 64)

    return snap(width), snap(height)


# Draw Things' Metal backend occasionally aborts with this ccv assertion after
# sampling, usually while decoding under memory pressure. It is not a prompt or
# project error, and a fresh process at a smaller canvas often gets through.
_METAL_CRASH_MARKERS = (
    "mpgetbuffer",
    "ccv_nnc_mps",
    "aligned_ptr == bufptr",
)


def is_metal_crash(output: str) -> bool:
    text = (output or "").lower()
    return any(marker in text for marker in _METAL_CRASH_MARKERS)


def fallback_drawthings_size(width: int, height: int) -> tuple[int, int]:
    """Three-quarters of the canvas, still on the CLI's 64 px grid."""

    def snap(value: int) -> int:
        return max(256, int(round(value * 0.75 / 64)) * 64)

    return snap(width), snap(height)


def _drawthings_command(
    cli: str,
    chosen: str,
    prompt_file: Path,
    width: int,
    height: int,
    seed: int,
    reference_images: list[Path] | None,
    init_image: Path | None,
    strength: float | None,
    output: Path,
) -> list[str]:
    args = [
        cli,
        "generate",
        "--model",
        chosen,
        "--prompt-file",
        str(prompt_file),
        "--width",
        str(width),
        "--height",
        str(height),
        "--seed",
        str(seed),
        "--disable-preview",
    ]
    for reference in reference_images or []:
        if reference.is_file():
            args += ["--image", str(reference)]
    # img2img refinement: the approved frame is the starting point, and strength
    # decides how far the model may travel from it.
    if init_image is not None and init_image.is_file():
        args += ["--image", str(init_image)]
        if strength is not None:
            args += ["--strength", f"{float(strength):.2f}"]
    args += ["--output", str(output)]
    return args


def _run_drawthings(args: list[str], raw_path: Path) -> subprocess.CompletedProcess:
    try:
        return job_service.run_process(
            args,
            timeout=DRAWTHINGS_TIMEOUT,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
    except subprocess.TimeoutExpired as exc:
        raw_path.unlink(missing_ok=True)
        raise ProviderUnavailable(
            "Draw Things did not finish within 30 minutes; the model may not fit in memory."
        ) from exc
    except OSError as exc:
        raise ProviderUnavailable(f"Could not start draw-things-cli: {exc}") from exc


def _drawthings_output(process: subprocess.CompletedProcess) -> str:
    return "\n".join(
        part for part in ((process.stderr or ""), (process.stdout or "")) if part
    ).strip()


def _metal_crash_message(
    output: str, first: tuple[int, int], retry: tuple[int, int]
) -> str:
    tail = output[-400:] if output else ""
    return (
        "Draw Things crashed in its Metal backend (MPS buffer assertion) at "
        f"{first[0]}×{first[1]} and again at {retry[0]}×{retry[1]}. This is a Draw "
        "Things/Metal bug under memory pressure, not a project error: retry the image, "
        "close other memory-heavy apps, or draw it in the Draw Things app or ComfyUI."
        + (f"\n{tail}" if tail else "")
    )


def _generate_drawthings_cli(
    out_path: Path,
    *,
    width: int,
    height: int,
    prompt: str,
    model: str = "",
    reference_images: list[Path] | None = None,
    init_image: Path | None = None,
    strength: float | None = None,
) -> dict:
    """Draw with Draw Things' own inference stack through draw-things-cli.

    The CLI loads the model's recommended settings (steps, CFG, sampler), so the
    app only overrides canvas, seed and output. One process per image; it writes
    the PNG itself and exits.
    """
    status = drawthings_status()
    if not status["available"]:
        raise ProviderUnavailable(status["detail"])
    known = {item["id"] for item in status["models"]}
    chosen = (model or status["default_model"]).strip()
    if chosen not in known:
        raise ProviderUnavailable(
            f"Draw Things does not have {chosen!r} downloaded. Available: "
            + ", ".join(sorted(known))
        )

    gen_w, gen_h = _drawthings_size(width, height)
    seed = random.randint(1, 2**31 - 1)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    prompt_file = out_path.with_suffix(".prompt.txt")
    prompt_file.write_text(prompt.strip() + "\n", encoding="utf-8")
    raw_path = out_path.with_name(out_path.stem + ".dt.png")

    def command(w: int, h: int) -> list[str]:
        return _drawthings_command(
            status["cli"],
            chosen,
            prompt_file,
            w,
            h,
            seed,
            reference_images,
            init_image,
            strength,
            raw_path,
        )

    process = _run_drawthings(command(gen_w, gen_h), raw_path)
    assisted = False
    if process.returncode != 0 or not raw_path.is_file():
        output = _drawthings_output(process)
        raw_path.unlink(missing_ok=True)
        retry_w, retry_h = fallback_drawthings_size(gen_w, gen_h)
        if is_metal_crash(output) and (retry_w, retry_h) != (gen_w, gen_h):
            # A fresh process at a smaller canvas avoids the MPS buffer that just
            # crashed; the final frame is still scaled to the requested size.
            process = _run_drawthings(command(retry_w, retry_h), raw_path)
            if process.returncode == 0 and raw_path.is_file():
                gen_w, gen_h = retry_w, retry_h
                assisted = True
            else:
                output = _drawthings_output(process)
                raw_path.unlink(missing_ok=True)
                if is_metal_crash(output):
                    raise ProviderUnavailable(
                        _metal_crash_message(output, (gen_w, gen_h), (retry_w, retry_h))
                    )
                raise ProviderUnavailable(
                    "Draw Things CLI failed after a Metal crash retry: "
                    + (output[-600:] if output else f"exit status {process.returncode}")
                )
        else:
            raise ProviderUnavailable(
                "Draw Things CLI failed: "
                + (output[-600:] if output else f"exit status {process.returncode}")
            )

    try:
        ffmpeg_service.run(
            [
                "-y",
                "-loglevel",
                "error",
                "-i",
                str(raw_path),
                "-vf",
                f"scale={width}:{height}:force_original_aspect_ratio=increase,"
                f"crop={width}:{height}",
                "-frames:v",
                "1",
                str(out_path),
            ],
            timeout=120,
        )
    finally:
        raw_path.unlink(missing_ok=True)

    info = ffmpeg_service.probe(out_path)
    if not info.get("width") or not info.get("height"):
        raise ProviderUnavailable("Draw Things produced an image that could not be read back.")
    return {
        "provider": "draw-things",
        "model": chosen,
        "engine": "draw-things-cli",
        "seed": seed,
        "width": info["width"],
        "height": info["height"],
        "generated_size": [gen_w, gen_h],
        "metal_retry": assisted,
        "prompt_file": prompt_file.name,
        "references": len([p for p in (reference_images or []) if p.is_file()]),
    }


# --------------------------------------------------------------------------- #
# ComfyUI
# --------------------------------------------------------------------------- #

def _latent_size(width: int, height: int) -> tuple[int, int]:
    """Generate at most 1280 px on the long side, snapped to Z-Image's 16 px grid.

    The result is upscaled and cropped back to the project frame afterwards, which
    keeps the bf16 model inside this Mac's memory instead of paging for minutes.
    """
    scale = min(1.0, 1280 / max(width, height))
    gen_w = max(256, int(round(width * scale / 16)) * 16)
    gen_h = max(256, int(round(height * scale / 16)) * 16)
    return gen_w, gen_h


def checkpoint_workflow(
    *,
    prompt: str,
    width: int,
    height: int,
    seed: int,
    checkpoint: str,
    steps: int = 4,
    cfg: float = 1.0,
) -> dict:
    """A single-checkpoint graph (SDXL-Turbo style) for ComfyUI."""
    return {
        "1": {
            "class_type": "CheckpointLoaderSimple",
            "inputs": {"ckpt_name": checkpoint},
        },
        "2": {
            "class_type": "CLIPTextEncode",
            "inputs": {"clip": ["1", 1], "text": prompt},
        },
        "3": {
            "class_type": "CLIPTextEncode",
            "inputs": {
                "clip": ["1", 1],
                "text": "blurry, low quality, watermark, text, deformed",
            },
        },
        "4": {
            "class_type": "EmptyLatentImage",
            "inputs": {"width": width, "height": height, "batch_size": 1},
        },
        "5": {
            "class_type": "KSampler",
            "inputs": {
                "model": ["1", 0],
                "positive": ["2", 0],
                "negative": ["3", 0],
                "latent_image": ["4", 0],
                "seed": seed,
                "steps": steps,
                "cfg": cfg,
                "sampler_name": "euler_ancestral",
                "scheduler": "normal",
                "denoise": 1.0,
            },
        },
        "6": {
            "class_type": "VAEDecode",
            "inputs": {"samples": ["5", 0], "vae": ["1", 2]},
        },
        "7": {
            "class_type": "SaveImage",
            "inputs": {"images": ["6", 0], "filename_prefix": "ads"},
        },
    }


def z_image_workflow(
    *,
    prompt: str,
    width: int,
    height: int,
    seed: int,
    unet: str = DEFAULT_UNET,
    clip: str = DEFAULT_CLIP,
    vae: str = DEFAULT_VAE,
    steps: int = STEPS,
    cfg: float = CFG,
    shift: float = SHIFT,
) -> dict:
    """The API-format graph ComfyUI's own Z-Image Turbo template uses."""
    return {
        "28": {
            "class_type": "UNETLoader",
            "inputs": {"unet_name": unet, "weight_dtype": "default"},
        },
        "30": {
            "class_type": "CLIPLoader",
            "inputs": {"clip_name": clip, "type": "lumina2", "device": "default"},
        },
        "29": {"class_type": "VAELoader", "inputs": {"vae_name": vae}},
        "11": {
            "class_type": "ModelSamplingAuraFlow",
            "inputs": {"model": ["28", 0], "shift": shift},
        },
        "27": {
            "class_type": "CLIPTextEncode",
            "inputs": {"clip": ["30", 0], "text": prompt},
        },
        "33": {
            "class_type": "ConditioningZeroOut",
            "inputs": {"conditioning": ["27", 0]},
        },
        "13": {
            "class_type": "EmptySD3LatentImage",
            "inputs": {"width": width, "height": height, "batch_size": 1},
        },
        "3": {
            "class_type": "KSampler",
            "inputs": {
                "model": ["11", 0],
                "positive": ["27", 0],
                "negative": ["33", 0],
                "latent_image": ["13", 0],
                "seed": seed,
                "steps": steps,
                "cfg": cfg,
                "sampler_name": "res_multistep",
                "scheduler": "simple",
                "denoise": 1.0,
            },
        },
        "8": {"class_type": "VAEDecode", "inputs": {"samples": ["3", 0], "vae": ["29", 0]}},
        "9": {"class_type": "SaveImage", "inputs": {"images": ["8", 0], "filename_prefix": "ads"}},
    }


def _comfyui_upload(url: str, source_image: Path) -> str:
    """Hand a local frame to ComfyUI's input folder; returns the LoadImage name."""
    try:
        with httpx.Client(timeout=httpx.Timeout(30.0, read=120.0)) as client:
            upload = client.post(
                f"{url}/upload/image",
                files={"image": (source_image.name, source_image.read_bytes(), "image/png")},
                data={"overwrite": "true"},
            )
            if upload.status_code >= 400:
                raise ProviderUnavailable(
                    "ComfyUI could not accept the source image: " + _comfy_error(upload)
                )
            uploaded = upload.json() or {}
    except ProviderUnavailable:
        raise
    except httpx.HTTPError as exc:
        raise ProviderUnavailable(f"ComfyUI request failed: {exc}") from exc
    name = uploaded.get("name") or source_image.name
    if uploaded.get("subfolder"):
        name = f"{uploaded['subfolder']}/{name}"
    return name


def _comfyui_submit(
    settings: Settings,
    workflow: dict,
    *,
    out_path: Path,
    prompt_text: str,
    width: int,
    height: int,
    action: str,
) -> dict:
    """Queue one API-format graph, fetch its image and normalise it to the frame.

    Text-to-image and img2img differ only in the graph they send; queueing,
    polling, downloading, cropping and validation live here once.
    """
    url = settings.comfyui_base_url.rstrip("/")
    _save_prompt(out_path, prompt_text)
    try:
        with httpx.Client(timeout=httpx.Timeout(30.0, read=60.0)) as client:
            queued = client.post(
                f"{url}/prompt",
                json={"prompt": workflow, "client_id": uuid.uuid4().hex},
            )
            if queued.status_code >= 400:
                raise ProviderUnavailable(
                    f"ComfyUI rejected the {action} workflow: " + _comfy_error(queued)
                )
            prompt_id = (queued.json() or {}).get("prompt_id")
            if not prompt_id:
                raise ProviderUnavailable("ComfyUI did not return a prompt id.")
            entry = _wait_for_prompt(client, url, prompt_id)
            image_ref = _first_image(entry)
            raw = client.get(
                f"{url}/view",
                params={
                    "filename": image_ref["filename"],
                    "subfolder": image_ref.get("subfolder", ""),
                    "type": image_ref.get("type", "output"),
                },
            )
            raw.raise_for_status()
            payload = raw.content
    except ProviderUnavailable:
        raise
    except httpx.HTTPError as exc:
        raise ProviderUnavailable(f"ComfyUI request failed: {exc}") from exc

    if not payload:
        raise ProviderUnavailable("ComfyUI returned an empty image.")

    out_path.parent.mkdir(parents=True, exist_ok=True)
    raw_path = out_path.with_name(out_path.stem + ".raw.png")
    raw_path.write_bytes(payload)
    try:
        # Generate oversized, then crop to the project's exact frame.
        ffmpeg_service.run(
            [
                "-y",
                "-loglevel",
                "error",
                "-i",
                str(raw_path),
                "-vf",
                f"scale={width}:{height}:force_original_aspect_ratio=increase,"
                f"crop={width}:{height}",
                "-frames:v",
                "1",
                str(out_path),
            ],
            timeout=120,
        )
    finally:
        raw_path.unlink(missing_ok=True)

    info = ffmpeg_service.probe(out_path)
    if not info.get("width") or not info.get("height"):
        raise ProviderUnavailable("The generated image could not be read back.")
    return {
        "prompt_id": prompt_id,
        "width": info["width"],
        "height": info["height"],
        "prompt_file": out_path.with_suffix(".prompt.txt").name,
    }


def _generate_comfyui(
    settings: Settings, out_path: Path, *, width: int, height: int, prompt: str, model: str = ""
) -> dict:
    status = comfyui_status(settings)
    if not status["available"]:
        raise ProviderUnavailable(status["detail"])

    seed = random.randint(0, 2**31 - 1)
    latent_w, latent_h = _latent_size(width, height)
    checkpoints = {
        item["id"] for item in status.get("models", []) if item.get("engine") == "checkpoint"
    }
    unets = {
        item["id"] for item in status.get("models", []) if item.get("engine") == "z-image"
    }
    chosen = (model or status.get("default_model") or "").strip()
    if chosen not in checkpoints | unets:
        raise ProviderUnavailable(
            f"ComfyUI cannot see the model {chosen!r}. Available: "
            + ", ".join(sorted(checkpoints | unets))
        )
    text = prompt.strip() or "cinematic film still"
    if chosen in checkpoints:
        workflow = checkpoint_workflow(
            prompt=text,
            width=latent_w,
            height=latent_h,
            seed=seed,
            checkpoint=chosen,
        )
        action = "Z-Image"
    else:
        workflow = z_image_workflow(
            prompt=text,
            width=latent_w,
            height=latent_h,
            seed=seed,
            unet=chosen,
        )
        action = "Z-Image"

    info = _comfyui_submit(
        settings,
        workflow,
        out_path=out_path,
        prompt_text=text,
        width=width,
        height=height,
        action=action,
    )
    return {
        "provider": "comfyui",
        "model": chosen,
        "engine": "checkpoint" if chosen in checkpoints else "z-image",
        "seed": seed,
        "latent_size": [latent_w, latent_h],
        "width": info["width"],
        "height": info["height"],
        "prompt_id": info["prompt_id"],
        "prompt_file": info["prompt_file"],
    }


def _wait_for_prompt(client: httpx.Client, url: str, prompt_id: str) -> dict:
    deadline = time.monotonic() + GENERATION_TIMEOUT
    while time.monotonic() < deadline:
        try:
            job_service.check_cancel()
        except job_service.JobCancelled:
            # Stop ComfyUI too, so a cancelled image is not left rendering.
            try:
                client.post(f"{url}/interrupt", json={"prompt_id": prompt_id})
            except httpx.HTTPError:
                pass
            raise
        history = client.get(f"{url}/history/{prompt_id}")
        history.raise_for_status()
        entry = (history.json() or {}).get(prompt_id)
        if entry:
            status = (entry.get("status") or {}).get("status_str", "")
            if status == "error":
                raise ProviderUnavailable(
                    "ComfyUI failed to generate the image: " + _comfy_messages(entry)
                )
            if entry.get("outputs"):
                return entry
        time.sleep(POLL_SECONDS)
    raise ProviderUnavailable(
        f"ComfyUI did not finish within {GENERATION_TIMEOUT / 60:.0f} minutes. "
        "Z-Image on a 16 GB Mac can be slow; check the ComfyUI window for progress."
    )


def _first_image(entry: dict) -> dict:
    for output in (entry.get("outputs") or {}).values():
        images = output.get("images") or []
        if images:
            return images[0]
    raise ProviderUnavailable("ComfyUI finished but produced no image.")


def _comfy_messages(entry: dict) -> str:
    for message in (entry.get("status") or {}).get("messages", []):
        if isinstance(message, list) and message and message[0] == "execution_error":
            detail = message[1] if len(message) > 1 else {}
            return str(detail.get("exception_message") or detail)[:300]
    return "unknown error"


def _comfy_error(response: httpx.Response) -> str:
    try:
        data = response.json()
    except (json.JSONDecodeError, ValueError):
        return response.text[:300]
    error = data.get("error") or {}
    if isinstance(error, dict):
        message = error.get("message") or ""
        details = error.get("details") or ""
        return f"{message} {details}".strip()[:300] or json.dumps(data)[:300]
    return str(error)[:300]


# --------------------------------------------------------------------------- #
# Refinement (img2img)
# --------------------------------------------------------------------------- #

REFINE_MAX_STRENGTH = 0.85
DEFAULT_REFINE_PROMPT = (
    "photorealistic 3D render, physically based materials and lighting, "
    "subsurface scattering, ray-traced shadows, cinematic depth of field"
)


def refine(
    settings: Settings,
    provider: str,
    *,
    source_image: Path,
    out_path: Path,
    prompt: str = "",
    model: str = "",
    strength: float = 0.4,
    width: int,
    height: int,
    seed_text: str = "",
) -> dict:
    """Re-denoise an approved frame instead of redrawing it (img2img).

    `strength` is how far the engine may travel from the source: 0.15 polishes
    skin and light, 0.5 repaints the surface while keeping the composition. The
    source file is never modified; the result is a new asset the user reviews.
    """
    if not source_image.is_file():
        raise ProviderUnavailable("The approved image file is missing on disk.")
    value = max(0.05, min(REFINE_MAX_STRENGTH, float(strength)))
    text = (prompt or "").strip() or DEFAULT_REFINE_PROMPT
    _save_prompt(out_path, text)
    if provider == "mock":
        return _refine_mock(out_path, width, height, seed_text or text, value)
    if provider == "draw-things":
        info = _generate_drawthings_cli(
            out_path,
            width=width,
            height=height,
            prompt=text,
            model=model,
            init_image=source_image,
            strength=value,
        )
        return {**info, "strength": value, "refined_from": str(source_image.name)}
    if provider == "comfyui":
        return _refine_comfyui(
            settings,
            out_path,
            source_image,
            text=text,
            model=model,
            strength=value,
            width=width,
            height=height,
        )
    raise ProviderUnavailable(f"Unknown image provider: {provider}")


def _refine_mock(
    out_path: Path, width: int, height: int, seed_text: str, strength: float
) -> dict:
    info = _generate_mock(out_path, width, height, f"{seed_text}:refine:{strength:.2f}")
    return {**info, "provider": "mock", "strength": strength, "engine": "mock-img2img"}


def _refine_comfyui(
    settings: Settings,
    out_path: Path,
    source_image: Path,
    *,
    text: str,
    model: str,
    strength: float,
    width: int,
    height: int,
) -> dict:
    """SDXL img2img through ComfyUI: upload the frame, sample from its latent."""
    url = settings.comfyui_base_url.rstrip("/")
    status = comfyui_status(settings)
    if not status["available"]:
        raise ProviderUnavailable(status["detail"])
    checkpoints = [
        item["id"] for item in status.get("models", []) if item.get("engine") == "checkpoint"
    ]
    if not checkpoints:
        raise ProviderUnavailable(
            "ComfyUI has no SDXL checkpoint loaded; Z-Image is text-to-image only. "
            "Install an SDXL checkpoint or refine with Draw Things."
        )
    chosen = (model or checkpoints[0]).strip()
    if chosen not in checkpoints:
        raise ProviderUnavailable(
            f"ComfyUI cannot see the checkpoint {chosen!r}. Available: "
            + ", ".join(sorted(checkpoints))
        )

    seed = random.randint(0, 2**31 - 1)
    latent_w, latent_h = _latent_size(width, height)
    image_name = _comfyui_upload(url, source_image)

    workflow = sdxl_img2img_workflow(
        prompt=text,
        image_name=image_name,
        width=latent_w,
        height=latent_h,
        seed=seed,
        checkpoint=chosen,
        strength=strength,
    )
    info = _comfyui_submit(
        settings,
        workflow,
        out_path=out_path,
        prompt_text=text,
        width=width,
        height=height,
        action="SDXL refinement",
    )
    return {
        "provider": "comfyui",
        "model": chosen,
        "engine": "sdxl-img2img",
        "seed": seed,
        "strength": strength,
        "width": info["width"],
        "height": info["height"],
        "prompt_id": info["prompt_id"],
        "prompt_file": info["prompt_file"],
    }
