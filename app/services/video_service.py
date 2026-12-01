"""Video providers.

`mock` holds an approved image for the scene duration with FFmpeg so the
pipeline can be exercised without a video model.

`ltx-video` really animates the approved image: a warm local worker runs the
LTX-Video 0.9.6 checkout (2B distilled), encoding prompts on CPU and sampling
on MPS with the image as a frame-0 conditioning item. The worker stays alive
between clips so T5 is not reloaded for every job, then exits after
`ADS_LTX_IDLE_SEC` (default 120 s) without work to release ~9.8 GB. The clip is
normalised to the project's frame size and scene duration with FFmpeg.
"""

from __future__ import annotations

import atexit
import json
import os
import random
import select
import shutil
import subprocess
import tempfile
import threading
import time
import uuid
from pathlib import Path

from ..config import Settings
from . import ffmpeg_service, job_service
from .image_service import ProviderUnavailable

LTX_ROOT = Path(os.environ.get("ADS_LTX_ROOT", Path.home() / "AI-Video-Studio" / "LTX-Video")).expanduser()
LTX_PYTHON = Path(
    os.environ.get("ADS_LTX_PYTHON", LTX_ROOT / ".venv" / "bin" / "python")
).expanduser()
LTX_CONFIG = os.environ.get("ADS_LTX_CONFIG", "configs/ltxv-2b-0.9.6-distilled.yaml")
LTX_RUNNER = Path(
    os.environ.get(
        "ADS_LTX_RUNNER",
        Path(__file__).resolve().parents[2] / "scripts" / "ltx_i2v.py",
    )
)
LTX_CHECKPOINT = os.environ.get("ADS_LTX_CHECKPOINT", "ltxv-2b-0.9.6-distilled-04-25.safetensors")
LTX_FPS = 24
LTX_MIN_FRAMES = 25
LTX_MAX_FRAMES = 121  # 5 s at 24 fps: the 2B model's practical limit here
LTX_TIMEOUT = 3600.0

# Wan 2.1 (1.3B text-to-video, or the I2V checkpoints for image conditioning).
# Tested as an experimental second engine: it is detected, never required.
WAN_ROOT = Path(
    os.environ.get("ADS_WAN_ROOT", Path.home() / "AI-Video-Studio" / "Wan2.1")
).expanduser()
WAN_PYTHON = Path(
    os.environ.get("ADS_WAN_PYTHON", WAN_ROOT / ".venv" / "bin" / "python")
).expanduser()
WAN_CHECKPOINT = os.environ.get("ADS_WAN_CHECKPOINT", "Wan2.1-T2V-1.3B")
WAN_RUNNER = Path(
    os.environ.get(
        "ADS_WAN_RUNNER", Path(__file__).resolve().parents[2] / "scripts" / "wan_i2v.py"
    )
)
WAN_FPS = 16
WAN_MAX_SECONDS = 5.0
WAN_TIMEOUT = 3600.0

# One warm worker per app process: it keeps T5 loaded so consecutive clips only
# pay for prompt encoding and sampling. Access is serialised by a lock.
_ltx_worker: subprocess.Popen | None = None
_ltx_worker_key: tuple[str, str] | None = None
_ltx_worker_log: Path | None = None
_ltx_worker_lock = threading.Lock()


def mock_status() -> dict:
    available = bool(ffmpeg_service.binary("ffmpeg"))
    return {
        "id": "mock",
        "name": "Mock clip (FFmpeg still image)",
        "available": available,
        "detail": (
            "Turns an approved image into a short clip so the timeline and export can be built."
            if available
            else "FFmpeg is required for the mock video provider."
        ),
    }


def ltx_checkpoint() -> Path | None:
    """Locate the distilled checkpoint: explicit path, checkout, then HF cache."""
    explicit = Path(LTX_CHECKPOINT).expanduser()
    if explicit.is_file():
        return explicit
    local = LTX_ROOT / LTX_CHECKPOINT
    if local.is_file():
        return local
    cache = Path.home() / ".cache" / "huggingface" / "hub" / "models--Lightricks--LTX-Video"
    matches = sorted(cache.glob(f"snapshots/*/{LTX_CHECKPOINT}"))
    return matches[0] if matches else None


def ltx_status() -> dict:
    inference = LTX_ROOT / "inference.py"
    config = LTX_ROOT / LTX_CONFIG
    missing = []
    if not inference.is_file():
        missing.append("inference.py")
    if not LTX_PYTHON.is_file():
        missing.append("its Python environment (LTX-Video/.venv)")
    if not config.is_file():
        missing.append(LTX_CONFIG)
    if not LTX_RUNNER.is_file():
        missing.append("scripts/ltx_i2v.py")
    checkpoint = ltx_checkpoint()
    if checkpoint is None:
        missing.append(LTX_CHECKPOINT)
    available = not missing
    model = checkpoint.stem if checkpoint else ""
    return {
        "id": "ltx-video",
        "name": f"LTX-Video 0.9.6 · {model}" if model else "LTX-Video 0.9.6 (local)",
        "available": available,
        "path": str(LTX_ROOT),
        "python": str(LTX_PYTHON),
        "config": LTX_CONFIG,
        "checkpoint": str(checkpoint) if checkpoint else "",
        "model": model,
        "detail": (
            f"LTX-Video image-to-video at {LTX_ROOT} using {checkpoint.name}."
            if available
            else "LTX-Video is missing: " + ", ".join(missing)
        ),
    }


def wan_checkpoint() -> Path | None:
    """The configured Wan checkpoint folder: explicit path, then the checkout."""
    explicit = Path(WAN_CHECKPOINT).expanduser()
    if explicit.is_dir():
        return explicit
    local = WAN_ROOT / WAN_CHECKPOINT
    return local if local.is_dir() else None


def _wan_has_weights(directory: Path) -> bool:
    if (directory / "model_index.json").is_file():
        return True
    return any(directory.glob("*.safetensors")) or any(directory.glob("*.pt"))


def wan_mode(checkpoint: Path | None) -> str:
    return "image-to-video" if checkpoint and "i2v" in checkpoint.name.lower() else "text-to-video"


def wan_status() -> dict:
    missing: list[str] = []
    if not WAN_RUNNER.is_file():
        missing.append("scripts/wan_i2v.py")
    if not WAN_PYTHON.is_file():
        missing.append("its Python environment")
    checkpoint = wan_checkpoint()
    if checkpoint is None:
        missing.append(WAN_CHECKPOINT)
    elif not _wan_has_weights(checkpoint):
        missing.append(f"weights in {checkpoint.name}")
    available = not missing
    mode = wan_mode(checkpoint)
    return {
        "id": "wan-2.1",
        "name": "Wan 2.1 (local, experimental)",
        "available": available,
        "path": str(WAN_ROOT),
        "python": str(WAN_PYTHON),
        "checkpoint": str(checkpoint) if checkpoint else "",
        "mode": mode,
        "detail": (
            f"Wan 2.1 {mode} at {checkpoint.name}: clips are 5 s, 16 fps."
            if available
            else "Wan 2.1 is missing: " + ", ".join(missing)
        ),
    }


def providers(settings: Settings) -> list[dict]:
    return [mock_status(), ltx_status(), wan_status()]


def max_scene_seconds(provider: str) -> float:
    """Longest clip an engine animates natively.

    Asking LTX for more does not make a longer shot: the exporter stretches the
    five-second take, which plays in slow motion. Long films get more scenes.
    """
    if provider == "ltx-video":
        return LTX_MAX_FRAMES / LTX_FPS
    if provider == "wan-2.1":
        return WAN_MAX_SECONDS
    return 10.0


def generate(
    settings: Settings,
    provider: str,
    *,
    image_path: Path,
    out_path: Path,
    duration_sec: float,
    width: int,
    height: int,
    prompt: str = "",
) -> dict:
    if provider == "mock":
        return _generate_mock(image_path, out_path, duration_sec, width, height)
    if provider == "ltx-video":
        return _generate_ltx(
            image_path,
            out_path,
            duration_sec=duration_sec,
            width=width,
            height=height,
            prompt=prompt,
        )
    if provider == "wan-2.1":
        return _generate_wan(
            image_path,
            out_path,
            duration_sec=duration_sec,
            width=width,
            height=height,
            prompt=prompt,
        )
    raise ProviderUnavailable(f"Unknown video provider: {provider}")


def _wan_frames(duration_sec: float) -> int:
    """Wan samples 4k+1 frames at 16 fps; 5 s rounds up to 81 frames."""
    wanted = round(max(1.0, min(duration_sec, WAN_MAX_SECONDS)) * WAN_FPS)
    frames = ((wanted - 1 + 3) // 4) * 4 + 1
    return max(5, min(81, frames))


def _generate_wan(
    image_path: Path,
    out_path: Path,
    *,
    duration_sec: float,
    width: int,
    height: int,
    prompt: str,
) -> dict:
    """One Wan 2.1 clip in a subprocess, then normalised to the project frame."""
    status = wan_status()
    if not status["available"]:
        raise ProviderUnavailable(status["detail"])
    if not image_path.is_file():
        raise ProviderUnavailable("The approved image file is missing on disk.")

    frames = _wan_frames(duration_sec)
    workdir = out_path.parent / f".wan-{uuid.uuid4().hex[:8]}"
    workdir.mkdir(parents=True, exist_ok=True)
    seed = random.randint(0, 2**31 - 1)
    scale = min(1.0, 576 / max(width, height))
    gen_w = max(32, int(round(width * scale / 16)) * 16)
    gen_h = max(32, int(round(height * scale / 16)) * 16)
    raw_path = workdir / "wan.mp4"
    mode = wan_mode(Path(status["checkpoint"]))
    args = [
        str(WAN_PYTHON),
        str(WAN_RUNNER),
        "--checkpoint",
        str(status["checkpoint"]),
        "--output",
        str(raw_path),
        "--prompt",
        prompt.strip() or "subtle cinematic camera movement, natural motion",
        "--width",
        str(gen_w),
        "--height",
        str(gen_h),
        "--frames",
        str(frames),
        "--fps",
        str(WAN_FPS),
        "--seed",
        str(seed),
    ]
    if mode == "image-to-video":
        args += ["--image", str(image_path)]

    try:
        process = job_service.run_process(
            args,
            timeout=WAN_TIMEOUT,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        payload = _last_json_line(process.stdout or "")
        if process.returncode != 0 or not payload.get("ok") or not raw_path.is_file():
            detail = payload.get("error") or (process.stderr or "").strip()[-600:]
            raise ProviderUnavailable(
                "Wan 2.1 failed: " + (detail or f"exit status {process.returncode}")
            )

        raw_info = ffmpeg_service.probe(raw_path)
        raw_duration = raw_info.get("duration_sec") or frames / WAN_FPS
        factor = max(0.25, min(4.0, duration_sec / raw_duration)) if raw_duration else 1.0
        out_path.parent.mkdir(parents=True, exist_ok=True)
        ffmpeg_service.run(
            [
                "-y",
                "-loglevel",
                "error",
                "-i",
                str(raw_path),
                "-vf",
                (
                    f"scale={width}:{height}:force_original_aspect_ratio=increase,"
                    f"crop={width}:{height},fps=30,setpts=PTS*{factor:.5f},format=yuv420p"
                ),
                "-t",
                f"{duration_sec:.3f}",
                "-c:v",
                "libx264",
                "-preset",
                "veryfast",
                "-crf",
                "20",
                "-movflags",
                "+faststart",
                str(out_path),
            ],
            timeout=300,
        )
    except subprocess.TimeoutExpired as exc:
        raise ProviderUnavailable(
            "Wan 2.1 did not finish within an hour; try a shorter scene."
        ) from exc
    finally:
        shutil.rmtree(workdir, ignore_errors=True)

    info = ffmpeg_service.probe(out_path)
    if not info.get("duration_sec"):
        raise ProviderUnavailable("The Wan clip could not be read back.")
    return {
        "width": info.get("width"),
        "height": info.get("height"),
        "duration_sec": info.get("duration_sec"),
        "video_codec": info.get("video_codec"),
        "provider": "wan-2.1",
        "model": Path(status["checkpoint"]).name,
        "mode": mode,
        "seed": seed,
        "frames": frames,
        "generated_sec": round(frames / WAN_FPS, 2),
    }


def _last_json_line(text: str) -> dict:
    for line in reversed([line.strip() for line in text.splitlines() if line.strip()]):
        try:
            value = json.loads(line)
        except ValueError:
            continue
        if isinstance(value, dict):
            return value
    return {}


def _ltx_frames(duration_sec: float) -> int:
    """Frames to generate: (N * 8 + 1) near the scene duration, within limits."""
    wanted = round(max(1.0, duration_sec) * LTX_FPS)
    frames = ((max(1, wanted) - 1 + 4) // 8) * 8 + 1
    return max(LTX_MIN_FRAMES, min(LTX_MAX_FRAMES, frames))


def _worker_tail(limit: int = 1600) -> str:
    if not _ltx_worker_log or not _ltx_worker_log.is_file():
        return ""
    text = _ltx_worker_log.read_text(encoding="utf-8", errors="replace").strip()
    return text[-limit:]


def _stop_ltx_worker() -> None:
    global _ltx_worker, _ltx_worker_key
    worker, _ltx_worker = _ltx_worker, None
    _ltx_worker_key = None
    if worker is None:
        return
    try:
        if worker.stdin:
            worker.stdin.close()
    except OSError:
        pass
    worker.terminate()
    try:
        worker.wait(timeout=10)
    except subprocess.TimeoutExpired:
        worker.kill()
        worker.wait(timeout=5)


atexit.register(_stop_ltx_worker)


def _read_worker_line(worker: subprocess.Popen, timeout: float) -> dict:
    """Read one JSON line from the worker without relying on text buffering."""
    assert worker.stdout is not None
    deadline = time.monotonic() + timeout
    data = b""
    while b"\n" not in data:
        job_service.check_cancel()
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("LTX worker timed out")
        ready, _, _ = select.select([worker.stdout], [], [], min(remaining, 1.0))
        if not ready:
            # Loading T5 or sampling produce no stdout for minutes; silence is
            # not a timeout. Only the deadline above is.
            continue
        chunk = os.read(worker.stdout.fileno(), 65536)
        if not chunk:
            raise EOFError("The LTX worker stopped unexpectedly.")
        data += chunk
    return json.loads(data.split(b"\n", 1)[0].decode("utf-8"))


def _start_ltx_worker(checkpoint: str) -> subprocess.Popen:
    global _ltx_worker, _ltx_worker_key, _ltx_worker_log

    # Keep only the current worker's log; a restart should not pile up temp files.
    if _ltx_worker_log is not None:
        try:
            _ltx_worker_log.unlink()
        except OSError:
            pass
    log = tempfile.NamedTemporaryFile(
        prefix="ltx-worker-", suffix=".log", delete=False
    )
    log.close()
    _ltx_worker_log = Path(log.name)
    env = {**os.environ, "PYTORCH_ENABLE_MPS_FALLBACK": "1", "PYTHONUNBUFFERED": "1"}
    log_handle = open(_ltx_worker_log, "wb")
    try:
        worker = subprocess.Popen(
            [
                str(LTX_PYTHON),
                str(LTX_RUNNER),
                "--serve",
                "--checkpoint",
                checkpoint,
                "--config",
                str(LTX_ROOT / LTX_CONFIG),
            ],
            cwd=LTX_ROOT,
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=log_handle,
        )
    except OSError as exc:
        raise ProviderUnavailable(f"Could not start the LTX worker: {exc}") from exc
    finally:
        log_handle.close()

    try:
        ready = _read_worker_line(worker, timeout=1800)
    except job_service.JobCancelled:
        worker.kill()
        worker.wait(timeout=5)
        raise
    except (TimeoutError, EOFError) as exc:
        worker.kill()
        worker.wait(timeout=5)
        detail = _worker_tail()
        if detail:
            message = "The LTX worker did not start: " + detail
        elif isinstance(exc, TimeoutError):
            message = "The LTX worker did not start: no READY line within the startup limit"
        else:
            message = "The LTX worker did not start: the process exited without a READY line"
        raise ProviderUnavailable(message) from exc
    if not ready.get("ready"):
        worker.kill()
        raise ProviderUnavailable(f"Unexpected LTX worker handshake: {ready}")

    _ltx_worker = worker
    _ltx_worker_key = (checkpoint, str(LTX_ROOT / LTX_CONFIG))
    return worker


def _ensure_ltx_worker(checkpoint: str) -> subprocess.Popen:
    global _ltx_worker, _ltx_worker_key
    key = (checkpoint, str(LTX_ROOT / LTX_CONFIG))
    worker = _ltx_worker
    if worker is not None and worker.poll() is None and _ltx_worker_key == key:
        return worker
    _stop_ltx_worker()
    worker = _start_ltx_worker(checkpoint)
    _ltx_worker, _ltx_worker_key = worker, key
    return worker


def _run_ltx_job(
    checkpoint: str,
    *,
    prompt: str,
    image_path: Path,
    output_path: Path,
    height: int,
    width: int,
    frames: int,
    seed: int,
) -> dict:
    """Send one job to the warm worker, restarting it once if it died."""
    global _ltx_worker
    payload = {
        "prompt": prompt,
        "image": str(image_path),
        "output": str(output_path),
        "height": height,
        "width": width,
        "frames": frames,
        "fps": LTX_FPS,
        "seed": seed,
    }
    last_error: Exception | None = None
    for attempt in range(2):
        worker = _ensure_ltx_worker(checkpoint)
        try:
            assert worker.stdin is not None
            worker.stdin.write((json.dumps(payload) + "\n").encode("utf-8"))
            worker.stdin.flush()
            response = _read_worker_line(worker, timeout=LTX_TIMEOUT)
        except job_service.JobCancelled:
            # The warm worker is mid-sample; stop it so it cannot keep using MPS.
            _stop_ltx_worker()
            raise
        except TimeoutError:
            _stop_ltx_worker()
            raise
        except (BrokenPipeError, EOFError, OSError) as exc:
            last_error = exc
            _stop_ltx_worker()
            continue
        if response.get("ok"):
            return response
        error = str(response.get("error") or "unknown error")
        if "out of memory" in error.lower():
            _stop_ltx_worker()
        raise ProviderUnavailable("LTX-Video failed: " + error)
    raise ProviderUnavailable(
        "LTX-Video failed: "
        + str(last_error or "worker exited")
        + (("\n" + _worker_tail()) if _worker_tail() else "")
    )


def _generate_ltx(
    image_path: Path,
    out_path: Path,
    *,
    duration_sec: float,
    width: int,
    height: int,
    prompt: str,
) -> dict:
    status = ltx_status()
    if not status["available"]:
        raise ProviderUnavailable(status["detail"])
    if not image_path.is_file():
        raise ProviderUnavailable("The approved image file is missing on disk.")

    frames = _ltx_frames(duration_sec)
    workdir = out_path.parent / f".ltx-{uuid.uuid4().hex[:8]}"
    workdir.mkdir(parents=True, exist_ok=True)
    seed = random.randint(0, 2**31 - 1)
    # The 2B model runs at ~576 px on the long side, then FFmpeg upscales the
    # clip to the project frame. Generating 1080x1920 directly exhausts memory.
    scale = min(1.0, 576 / max(width, height))
    gen_w = max(32, int(round(width * scale / 32)) * 32)
    gen_h = max(32, int(round(height * scale / 32)) * 32)
    motion = prompt.strip() or "subtle cinematic camera movement, natural motion"

    # A failed job must not leave its scratch clip behind next to the project.
    try:
        try:
            with _ltx_worker_lock:
                _run_ltx_job(
                    status["checkpoint"],
                    prompt=motion,
                    image_path=image_path,
                    output_path=workdir / "ltx.mp4",
                    height=gen_h,
                    width=gen_w,
                    frames=frames,
                    seed=seed,
                )
        except ProviderUnavailable:
            raise
        except TimeoutError as exc:
            raise ProviderUnavailable(
                "LTX-Video did not finish within an hour; try a shorter scene."
            ) from exc
        except (OSError, EOFError, RuntimeError) as exc:
            raise ProviderUnavailable(f"LTX-Video failed: {exc}") from exc

        videos = sorted(workdir.glob("*.mp4"))
        if not videos:
            raise ProviderUnavailable("LTX-Video finished but wrote no MP4.")
        raw_path = videos[0]
        raw_info = ffmpeg_service.probe(raw_path)
        raw_duration = raw_info.get("duration_sec") or frames / LTX_FPS
        factor = (
            max(0.25, min(4.0, duration_sec / raw_duration)) if raw_duration else 1.0
        )

        out_path.parent.mkdir(parents=True, exist_ok=True)
        ffmpeg_service.run(
            [
                "-y",
                "-loglevel",
                "error",
                "-i",
                str(raw_path),
                "-vf",
                (
                    f"scale={width}:{height}:force_original_aspect_ratio=increase,"
                    f"crop={width}:{height},fps=30,setpts=PTS*{factor:.5f},format=yuv420p"
                ),
                "-t",
                f"{duration_sec:.3f}",
                "-c:v",
                "libx264",
                "-preset",
                "veryfast",
                "-crf",
                "20",
                "-movflags",
                "+faststart",
                str(out_path),
            ],
            timeout=300,
        )

        info = ffmpeg_service.probe(out_path)
        if not info.get("duration_sec"):
            raise ProviderUnavailable("The LTX clip could not be read back.")
        return {
            "width": info.get("width"),
            "height": info.get("height"),
            "duration_sec": info.get("duration_sec"),
            "video_codec": info.get("video_codec"),
            "provider": "ltx-video",
            "model": "ltxv-2b-0.9.6-distilled",
            "seed": seed,
            "frames": frames,
            "generated_sec": round(frames / LTX_FPS, 2),
        }
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


def _generate_mock(
    image_path: Path, out_path: Path, duration_sec: float, width: int, height: int
) -> dict:
    if not image_path.is_file():
        raise ProviderUnavailable("The approved image file is missing on disk.")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    duration = max(1.0, round(duration_sec, 2))
    ffmpeg_service.run(
        [
            "-y",
            "-loglevel",
            "error",
            "-loop",
            "1",
            "-i",
            str(image_path),
            "-t",
            f"{duration:.2f}",
            "-r",
            "30",
            "-vf",
            (
                f"scale={width}:{height}:force_original_aspect_ratio=increase,"
                f"crop={width}:{height},format=yuv420p"
            ),
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "23",
            "-movflags",
            "+faststart",
            str(out_path),
        ]
    )
    info = ffmpeg_service.probe(out_path)
    if not info.get("duration_sec"):
        raise ProviderUnavailable("FFmpeg produced a clip with no readable duration.")
    return {
        "width": info["width"],
        "height": info["height"],
        "duration_sec": info["duration_sec"],
        "video_codec": info["video_codec"],
        "provider": "mock",
    }
