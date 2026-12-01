"""Local tool status and small lifecycle controls for the Tools drawer.

The app already knows how to detect every engine it can use. This module puts
those detections in one place, adds the local CPU/memory reading, and exposes
only the start/stop actions that are safe and available on this Mac.
"""

from __future__ import annotations

import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import urlparse

from ..config import Settings
from . import (
    cloud_llm_service,
    drawthings_service,
    ffmpeg_service,
    image_service,
    lipsync_service,
    ollama_service,
    sound_service,
    tts_service,
    video_service,
)

OLLAMA_APP = Path("/Applications/Ollama.app")
_CACHE_TTL = 20.0
_TOOLS_CACHE: dict[tuple[str, str, str, str], tuple[float, dict]] = {}


class ToolActionError(RuntimeError):
    """A tool has no safe start/stop action, or the action failed."""


def _run(args: list[str], timeout: float = 3.0) -> subprocess.CompletedProcess | None:
    try:
        return subprocess.run(
            args, capture_output=True, text=True, timeout=timeout, check=False
        )
    except (OSError, subprocess.TimeoutExpired):
        return None


def _port_open(port: int, host: str = "127.0.0.1") -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.25)
        return sock.connect_ex((host, port)) == 0


def _memory_stats() -> dict:
    total = 0
    available = 0
    if sys.platform == "darwin":
        size = _run(["sysctl", "-n", "hw.memsize"])
        try:
            total = int((size.stdout if size else "").strip() or 0)
        except ValueError:
            total = 0
        vm = _run(["vm_stat"])
        text = vm.stdout if vm else ""
        match = re.search(r"page size of (\d+) bytes", text)
        page = int(match.group(1)) if match else 4096
        pages: dict[str, int] = {}
        for line in text.splitlines():
            found = re.match(r"Pages ([^:]+):\s+(\d+)\.", line)
            if found:
                pages[found.group(1).strip().lower()] = int(found.group(2))
        available = (
            pages.get("free", 0)
            + pages.get("inactive", 0)
            + pages.get("speculative", 0)
        ) * page
    else:
        meminfo = Path("/proc/meminfo")
        try:
            for line in meminfo.read_text(encoding="utf-8").splitlines():
                key, value = line.split(":", 1)
                if key == "MemTotal":
                    total = int(value.strip().split()[0]) * 1024
                elif key in {"MemAvailable", "MemFree"}:
                    candidate = int(value.strip().split()[0]) * 1024
                    if key == "MemAvailable" or not available:
                        available = candidate
        except (OSError, ValueError):
            pass
    if total <= 0:
        return {
            "total_bytes": 0,
            "used_bytes": 0,
            "available_bytes": 0,
            "percent": 0.0,
        }
    used = max(0, total - available)
    return {
        "total_bytes": total,
        "used_bytes": used,
        "available_bytes": available,
        "percent": round(used / total * 100, 1),
    }


def _process_stats(pid: int) -> dict:
    result = _run(["ps", "-p", str(pid), "-o", "%cpu=,rss="], timeout=2)
    cpu = 0.0
    rss = 0
    if result and result.stdout.strip():
        parts = result.stdout.split()
        try:
            cpu = float(parts[0])
            rss = int(parts[1]) * 1024
        except (IndexError, ValueError):
            pass
    return {"pid": pid, "cpu_percent": round(cpu, 1), "memory_bytes": rss}


def system_stats() -> dict:
    """A small, honest reading of the Mac this app is running on."""
    cores = os.cpu_count() or 1
    try:
        load_1, load_5, load_15 = os.getloadavg()
    except (AttributeError, OSError):
        load_1 = load_5 = load_15 = 0.0
    cpu_percent = round(min(100.0, load_1 / cores * 100.0), 1)
    memory = _memory_stats()
    state = "low"
    if cpu_percent >= 80 or memory["percent"] >= 85:
        state = "high"
    elif cpu_percent >= 50 or memory["percent"] >= 70:
        state = "medium"
    return {
        "cpu": {
            "percent": cpu_percent,
            "load_1": round(load_1, 2),
            "load_5": round(load_5, 2),
            "load_15": round(load_15, 2),
            "cores": cores,
        },
        "memory": memory,
        "process": _process_stats(os.getpid()),
        "state": state,
        "sampled_at": time.time(),
    }


def _tool(
    tool_id: str,
    name: str,
    group: str,
    state: str,
    detail: str,
    *,
    version: str = "",
    running: bool = False,
    hint: str = "",
    can_start: bool = False,
    can_stop: bool = False,
) -> dict:
    return {
        "id": tool_id,
        "name": name,
        "group": group,
        "state": state,
        "detail": detail,
        "version": version,
        "running": running,
        "hint": hint,
        "actions": {"start": can_start, "stop": can_stop},
    }


def _ollama_can_start() -> bool:
    return OLLAMA_APP.is_dir() or bool(shutil.which("ollama"))


def _comfyui_can_start() -> bool:
    return bool(shutil.which("comfyui"))


def _drawthings_can_start(status: dict) -> bool:
    return bool(status.get("installed") and not status.get("running") and not status.get("cli"))


def _state_for(
    available: bool,
    running: bool | None = None,
    *,
    installed: bool = True,
    can_start: bool = False,
) -> str:
    if available:
        if running:
            return "running"
        return "stopped" if can_start else "ready"
    return "stopped" if installed else "not-installed"


def _cache_key(settings: Settings) -> tuple[str, str, str, str]:
    return (
        str(settings.data_dir),
        str(settings.ollama_base_url),
        str(settings.comfyui_base_url),
        str(settings.voicestudio_base_url),
    )


def snapshot(settings: Settings, *, refresh: bool = False) -> dict:
    """Every local engine the studio can use, plus its current health.

    Tool probes are cached briefly: the drawer polls quietly and a few of the
    probes (Draw Things' CLI catalogue, `say -v ?`) are subprocesses. System
    CPU and memory are always read fresh.
    """
    system = system_stats()
    key = _cache_key(settings)
    cached = _TOOLS_CACHE.get(key)
    if not refresh and cached and time.monotonic() - cached[0] < _CACHE_TTL:
        return {**cached[1], "system": system}
    tools: list[dict] = []
    ollama = ollama_service.status(settings)
    ffmpeg = ffmpeg_service.status()
    database_ok = settings.db_path.exists()
    draw = drawthings_service.status()
    comfy = next(
        (item for item in image_service.providers(settings) if item.get("id") == "comfyui"),
        {},
    )
    tts = {item.get("id"): item for item in tts_service.providers(settings)}
    stories = {item.get("id"): item for item in cloud_llm_service.providers(settings)}

    ollama_installed = _ollama_can_start()
    ollama_available = bool(ollama.get("available"))
    tools.append(
        _tool(
            "ollama",
            "Ollama",
            "Core",
            _state_for(
                ollama_available,
                running=ollama_available,
                installed=ollama_installed,
            ),
            ollama.get("detail") or "Local story model server.",
            version=str(ollama.get("version") or ""),
            running=ollama_available,
            hint=(
                ""
                if ollama_available
                else "Click Start to launch Ollama."
                if ollama_installed
                else "Install Ollama from ollama.com, then refresh."
            ),
            can_start=ollama_installed and not ollama_available,
            can_stop=ollama_available,
        )
    )
    ffmpeg_available = bool(ffmpeg.get("available"))
    tools.append(
        _tool(
            "ffmpeg",
            "FFmpeg",
            "Core",
            "ready" if ffmpeg_available else "not-installed",
            ffmpeg.get("detail") or "Audio, video and export toolchain.",
            version=str(ffmpeg.get("version") or "").splitlines()[0] if ffmpeg.get("version") else "",
            hint="" if ffmpeg_available else "Install it with Homebrew: brew install ffmpeg.",
        )
    )
    tools.append(
        _tool(
            "database",
            "Database",
            "Core",
            "ready" if database_ok else "not-installed",
            f"SQLite project database at {settings.db_path}.",
            hint="" if database_ok else "Restart AI Drama Studio to recreate app.db.",
        )
    )
    draw_installed = bool(draw.get("installed"))
    draw_running = bool(draw.get("running"))
    draw_can_start = _drawthings_can_start(draw)
    draw_state = _state_for(
        bool(draw.get("available")),
        running=draw_running,
        installed=draw_installed,
        can_start=draw_can_start,
    )
    tools.append(
        _tool(
            "draw-things",
            "Draw Things",
            "Image",
            draw_state,
            draw.get("detail") or "Local image generator.",
            version=str(draw.get("version") or ""),
            running=draw_running,
            hint=(
                ""
                if draw_state in {"ready", "running"}
                else "Click Start to open Draw Things; then draw manually or install draw-things-cli."
                if draw_installed
                else "Install Draw Things from the Mac App Store."
            ),
            can_start=draw_can_start,
            can_stop=draw_running,
        )
    )
    comfy_available = bool(comfy.get("available"))
    comfy_installed = _comfyui_can_start() or comfy_available
    comfy_state = _state_for(
        comfy_available,
        running=comfy_available,
        installed=comfy_installed,
        can_start=comfy_installed and not comfy_available,
    )
    tools.append(
        _tool(
            "comfyui",
            "ComfyUI",
            "Image",
            comfy_state,
            (
                "ComfyUI's launcher was not found on PATH."
                if comfy_state == "not-installed"
                else comfy.get("detail") or "Optional second image engine."
            ),
            running=comfy_available,
            hint=(
                ""
                if comfy_available
                else "Click Start to launch ComfyUI on port 8188."
                if comfy_installed
                else "Install ComfyUI and put its launcher on PATH as comfyui."
            ),
            can_start=comfy_installed and not comfy_available,
            can_stop=comfy_available,
        )
    )
    video_hints = {
        "ltx-video": "Install the LTX-Video checkout, .venv and checkpoint.",
        "wan-2.1": "Install the Wan 2.1 environment and checkpoint under AI-Video-Studio/Wan2.1.",
    }
    for item in video_service.providers(settings):
        if item.get("id") == "mock":
            continue
        available = bool(item.get("available"))
        tools.append(
            _tool(
                item["id"],
                item.get("name") or item["id"],
                "Video",
                "ready" if available else "not-installed",
                item.get("detail") or "",
                version=str(item.get("model") or ""),
                hint="" if available else video_hints.get(item["id"], "Install this engine, then refresh."),
            )
        )
    voice = tts.get("voicestudio", {})
    voice_installed = bool(voice.get("available"))
    voice_running = bool(voice.get("running"))
    voice_state = _state_for(
        voice_installed,
        running=voice_running,
        installed=voice_installed,
        can_start=voice_installed and not voice_running,
    )
    tools.append(
        _tool(
            "voicestudio",
            "VoiceStudio",
            "Voice",
            voice_state,
            voice.get("detail") or "Local multi-language voice engine.",
            running=voice_running,
            hint=(
                ""
                if voice_running
                else "Click Start to launch VoiceStudio."
                if voice_installed
                else "Install VoiceStudio, then refresh."
            ),
            can_start=voice_installed and not voice_running,
            can_stop=voice_running,
        )
    )
    say_available = bool(tts.get("macos-say", {}).get("available"))
    tools.append(
        _tool(
            "macos-say",
            "macOS say",
            "Voice",
            "ready" if say_available else "not-installed",
            tts.get("macos-say", {}).get("detail") or "System speech synthesis.",
            hint="" if say_available else "say is built into macOS; check /usr/bin/say.",
        )
    )
    lipsync_hints = {
        "wav2lip": "Clone Wav2Lip with its checkpoints, then refresh.",
        "sadtalker": "Install SadTalker, then refresh.",
        "rhubarb": "Install Rhubarb and put rhubarb on PATH.",
        "manual": "",
    }
    for item in lipsync_service.providers():
        available = bool(item.get("available"))
        tools.append(
            _tool(
                f"lipsync-{item['id']}",
                item.get("name") or item["id"],
                "Lip sync",
                "ready" if available else "not-installed",
                item.get("detail") or "",
                hint="" if available else lipsync_hints.get(item["id"], "Install this engine, then refresh."),
            )
        )
    sound = sound_service.providers(settings)
    sound_available = any(
        item.get("available") for item in sound.get("music_providers", [])
    )
    tools.append(
        _tool(
            "sound-synth",
            "Local music & effects synth",
            "Sound",
            "ready" if sound_available else "not-installed",
            "A small FFmpeg pad/effect synth for the soundtrack.",
            hint="" if sound_available else "Install FFmpeg; the local synth uses it.",
        )
    )
    for item in stories.values():
        if item.get("id") not in {"openai", "gemini"}:
            continue
        available = bool(item.get("available"))
        key_env = item.get("key_env") or "the API key"
        tools.append(
            _tool(
                item["id"],
                item.get("name") or item["id"],
                "Cloud story",
                "configured" if available else "no-key",
                item.get("detail") or "",
                version=item.get("default_model") or "",
                hint="" if available else f"Add {key_env} to .env, then restart.",
            )
        )
    # Keep a stable, readable order even if a provider is missing.
    order = {"Core": 0, "Image": 1, "Video": 2, "Voice": 3, "Lip sync": 4, "Sound": 5, "Cloud story": 6}
    tools.sort(key=lambda item: (order.get(item["group"], 99), item["name"].lower()))
    startable = [
        item
        for item in tools
        if item["actions"]["start"] and item["state"] == "stopped"
    ]
    ready = [
        item for item in tools if item["state"] in {"ready", "running", "configured"}
    ]
    not_installed = [item for item in tools if item["state"] == "not-installed"]
    stopped = [item for item in tools if item["state"] == "stopped"]
    payload = {
        "tools": tools,
        "counts": {
            "total": len(tools),
            "ready": len(ready),
            "attention": len(tools) - len(ready),
            "startable": len(startable),
            "not_installed": len(not_installed),
            "stopped": len(stopped),
        },
    }
    _TOOLS_CACHE[key] = (time.monotonic(), payload)
    return {**payload, "system": system}


def _wait_for(check, timeout: float = 30.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if check():
            return True
        time.sleep(0.5)
    return False


def _open_app(name: str) -> None:
    result = _run(["open", "-a", name], timeout=20)
    if result is None or result.returncode != 0:
        raise ToolActionError(f"Could not open {name}.")


def _quit_app(name: str) -> None:
    result = _run(
        ["osascript", "-e", f'tell application "{name}" to quit'],
        timeout=20,
    )
    if result is None or result.returncode != 0:
        raise ToolActionError(f"Could not shut down {name}.")


def _stop_listener(port: int) -> bool:
    result = _run(["lsof", "-nP", f"-iTCP:{port}", "-sTCP:LISTEN", "-t"], timeout=5)
    pids = []
    if result and result.stdout:
        for line in result.stdout.splitlines():
            try:
                pids.append(int(line.strip()))
            except ValueError:
                continue
    if not pids:
        return not _port_open(port)
    for pid in pids:
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass
    return _wait_for(lambda: not _port_open(port), timeout=8)


def _start_ollama(settings: Settings) -> None:
    if OLLAMA_APP.is_dir():
        _open_app("Ollama")
    else:
        binary = shutil.which("ollama")
        if not binary:
            raise ToolActionError("Ollama is not installed. Install it to use local story models.")
        try:
            subprocess.Popen(
                [binary, "serve"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
        except OSError as exc:
            raise ToolActionError(f"Could not start Ollama: {exc}") from exc
    if not _wait_for(lambda: bool(ollama_service.status(settings).get("available")), 30):
        raise ToolActionError("Ollama did not start. Open it once, then try again.")


def _start_comfyui(settings: Settings) -> None:
    binary = shutil.which("comfyui")
    if not binary:
        raise ToolActionError("ComfyUI's launcher was not found. Start ComfyUI yourself, then refresh.")
    try:
        subprocess.Popen(
            [binary],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except OSError as exc:
        raise ToolActionError(f"Could not start ComfyUI: {exc}") from exc
    if not _wait_for(lambda: bool(image_service.comfyui_status(settings).get("available")), 45):
        raise ToolActionError("ComfyUI did not answer on its configured URL.")


def start_tool(settings: Settings, tool_id: str) -> dict:
    if tool_id == "ollama":
        _start_ollama(settings)
    elif tool_id == "voicestudio":
        try:
            tts_service.ensure_running(settings)
        except tts_service.TTSUnavailable as exc:
            raise ToolActionError(str(exc)) from exc
    elif tool_id == "comfyui":
        _start_comfyui(settings)
    elif tool_id == "draw-things":
        _open_app("Draw Things")
        if not _wait_for(drawthings_service.is_running, 15):
            raise ToolActionError("Draw Things opened but did not report running. Check the app, then refresh.")
    else:
        raise ToolActionError("This tool has no start action.")
    return snapshot(settings, refresh=True)


def stop_tool(settings: Settings, tool_id: str) -> dict:
    if tool_id == "ollama":
        port = urlparse(settings.ollama_base_url).port or 11434
        if not _stop_listener(port):
            raise ToolActionError("Ollama is still listening. Close it manually, then refresh.")
    elif tool_id == "comfyui":
        port = urlparse(settings.comfyui_base_url).port or 8188
        if not _stop_listener(port):
            raise ToolActionError("ComfyUI is still listening. Close it manually, then refresh.")
    elif tool_id == "voicestudio":
        _quit_app("VoiceStudio")
        if not _wait_for(lambda: not bool(tts_service.voicestudio_status(settings).get("running")), 10):
            raise ToolActionError("VoiceStudio is still running. Finish its prompt, then try again.")
    elif tool_id == "draw-things":
        _quit_app("Draw Things")
        if not _wait_for(lambda: not drawthings_service.is_running(), 10):
            raise ToolActionError("Draw Things is still running. Finish its prompt, then try again.")
    else:
        raise ToolActionError("This tool has no shutdown action.")
    return snapshot(settings, refresh=True)


def start_missing(settings: Settings) -> dict:
    attempted: list[dict] = []
    errors: list[dict] = []
    data = snapshot(settings, refresh=True)
    candidates = [
        item
        for item in data["tools"]
        if item["actions"]["start"] and item["state"] == "stopped"
    ]
    for item in candidates:
        try:
            start_tool(settings, item["id"])
            attempted.append({"id": item["id"], "name": item["name"]})
        except ToolActionError as exc:
            errors.append({"id": item["id"], "name": item["name"], "error": str(exc)})
    if candidates:
        data = snapshot(settings, refresh=True)
    data["results"] = {"started": attempted, "errors": errors}
    return data
