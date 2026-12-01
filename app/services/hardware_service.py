"""Hardware and storage detection for model recommendations.

Everything here is read-only and local: a few `sysctl`/`sw_vers` calls, one
disk-usage read, and an optional `system_profiler` probe for Metal. Results are
cached only where they cannot change while the app runs.
"""

from __future__ import annotations

import json
import os
import platform
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

from ..config import Settings

GB = 1024**3


def _run(args: list[str], timeout: float = 2.0) -> str:
    try:
        result = subprocess.run(
            args, capture_output=True, text=True, timeout=timeout, check=False
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return result.stdout.strip() if result.returncode == 0 else ""


def _sysctl(name: str) -> str:
    return _run(["sysctl", "-n", name])


def ram_bytes() -> int:
    """Physical memory in bytes; sysctl is authoritative on macOS."""
    try:
        value = int(_sysctl("hw.memsize"))
        if value > 0:
            return value
    except ValueError:
        pass
    try:
        pages = os.sysconf("SC_PHYS_PAGES")
        page_size = os.sysconf("SC_PAGE_SIZE")
        return int(pages * page_size)
    except (ValueError, OSError):
        return 0


_metal_cache: dict | None = None


def metal_support() -> dict:
    """Metal availability where `system_profiler` reports it.

    Apple Silicon always has Metal; this probe is for the honest detail line and
    for Intel Macs, where it can differ. An unknown result is reported as
    unknown rather than guessed.
    """
    global _metal_cache
    if _metal_cache is not None:
        return dict(_metal_cache)
    if sys.platform != "darwin":
        _metal_cache = {"available": None, "detail": "Not a macOS device"}
        return dict(_metal_cache)
    try:
        raw = _run(["system_profiler", "SPDisplaysDataType", "-json"], timeout=4.0)
        data = json.loads(raw or "{}")
        gpus = data.get("SPDisplaysDataType") or []
        support = next(
            (gpu.get("spdisplays_metal") for gpu in gpus if gpu.get("spdisplays_metal")),
            "",
        )
        if support:
            available = "unsupported" not in str(support).lower()
            detail = str(support)
        elif platform.machine() == "arm64":
            # Newer macOS builds sometimes omit the key; Apple Silicon always has
            # Metal, so say that rather than reporting a false negative.
            available = True
            detail = "Apple Silicon (Metal built in)"
        else:
            available = None
            detail = "Metal support was not reported"
        _metal_cache = {"available": available, "detail": detail}
    except (ValueError, OSError):
        _metal_cache = {"available": None, "detail": "Metal support could not be detected"}
    return dict(_metal_cache)


PROFILES = (
    (8, "lightweight", "Lightweight Local AI", "Lightweight models only; limited AI video generation"),
    (16, "compact", "Compact Local AI", "Compact models and memory-efficient generation"),
    (24, "compact_small", "Compact & Small", "Compact and small models; higher quality generation"),
    (32, "medium_high", "Medium / High", "Medium and high quality model options"),
    (48, "high", "High Quality", "High quality models with more flexibility"),
    (10**6, "full", "Full Quality", "Full quality options where supported"),
)


def profile_for_ram(ram_gb: float) -> dict:
    """The RAM profile from the model-manager table, as an upper-bound match."""
    for limit, key, name, note in PROFILES:
        if ram_gb <= limit:
            return {"id": key, "name": name, "ram_gb": ram_gb, "note": note}
    return {"id": "full", "name": "Full Quality", "ram_gb": ram_gb, "note": PROFILES[-1][3]}


def report(settings: Settings) -> dict:
    """This Mac, its free storage, and the matching model profile."""
    memory = ram_bytes()
    ram_gb = round(memory / GB, 1) if memory else 0.0
    path = settings.data_dir
    if not path.exists():
        # A unit-test or first-run data dir may not exist yet; measure its parent.
        path = next((parent for parent in path.parents if parent.exists()), path)
    try:
        usage = shutil.disk_usage(path)
        storage = {
            "path": str(path),
            "total_bytes": usage.total,
            "used_bytes": usage.used,
            "free_bytes": usage.free,
        }
    except OSError:
        storage = {"path": str(path), "total_bytes": 0, "used_bytes": 0, "free_bytes": 0}
    architecture = platform.machine()
    chip = _sysctl("machdep.cpu.brand_string") or _sysctl("hw.model") or architecture
    system_version = platform.mac_ver()[0] or platform.release()
    device = "Mac" if sys.platform == "darwin" else platform.system()
    return {
        "device_type": device,
        "chip": chip,
        "architecture": architecture,
        "apple_silicon": architecture == "arm64" and sys.platform == "darwin",
        "ram_bytes": memory,
        "ram_gb": ram_gb,
        "storage": storage,
        "system_version": system_version,
        "metal": metal_support(),
        "profile": profile_for_ram(ram_gb),
        "detected_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }


def size_of(path: Path | None) -> int:
    """Bytes of a model file or folder, best effort (0 when absent)."""
    if path is None:
        return 0
    try:
        if path.is_file():
            return path.stat().st_size
        if path.is_dir():
            total = 0
            for child in path.rglob("*"):
                if child.is_file():
                    try:
                        total += child.stat().st_size
                    except OSError:
                        continue
            return total
    except OSError:
        return 0
    return 0
