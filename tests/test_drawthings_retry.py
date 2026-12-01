"""Draw Things' Metal crash is retried once at a smaller canvas."""

from __future__ import annotations

import subprocess
from pathlib import Path

from app.services import image_service

ASSERTION = (
    "Assertion failed: (aligned_ptr == bufptr), function mpgetbuffer, "
    "file ccv_nnc_mps.m, line 670."
)


def test_detects_the_ccv_mps_assertion():
    assert image_service.is_metal_crash(ASSERTION)
    assert image_service.is_metal_crash(f"Starting...\n{ASSERTION}\n")
    assert not image_service.is_metal_crash("CUDA out of memory")
    assert not image_service.is_metal_crash("")


def test_fallback_canvas_is_smaller_and_on_the_cli_grid():
    assert image_service.fallback_drawthings_size(1088, 1920) == (832, 1408)
    assert all(value % 64 == 0 for value in image_service.fallback_drawthings_size(512, 512))


def test_metal_crash_retries_at_a_smaller_size(monkeypatch, tmp_path: Path):
    calls: list[list[str]] = []

    def fake_status() -> dict:
        return {
            "available": True,
            "cli": "draw-things-cli",
            "default_model": "model.ckpt",
            "models": [{"id": "model.ckpt"}],
        }

    def fake_run(args, timeout, text, stdout, stderr):
        calls.append(args)
        output = Path(args[args.index("--output") + 1])
        if len(calls) == 1:
            return subprocess.CompletedProcess(args, 134, stdout="", stderr=ASSERTION)
        output.write_bytes(b"fake png")
        return subprocess.CompletedProcess(args, 0, stdout="", stderr="")

    monkeypatch.setattr(image_service, "drawthings_status", fake_status)
    monkeypatch.setattr(image_service.job_service, "run_process", fake_run)
    monkeypatch.setattr(image_service.ffmpeg_service, "run", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        image_service.ffmpeg_service,
        "probe",
        lambda path: {"width": 1088, "height": 1920},
    )

    result = image_service._generate_drawthings_cli(
        tmp_path / "out.png",
        width=1088,
        height=1920,
        prompt="a quiet street at night",
        model="model.ckpt",
    )

    assert len(calls) == 2
    assert calls[0][calls[0].index("--width") + 1] == "1088"
    assert calls[1][calls[1].index("--width") + 1] == "832"
    assert calls[1][calls[1].index("--height") + 1] == "1408"
    assert result["metal_retry"] is True
    assert result["generated_size"] == [832, 1408]
