"""LTX-Video adapter: frame maths, warm worker reuse and job payloads."""


import pytest

from app.services import ffmpeg_service, video_service


def test_frame_count_is_eight_k_plus_one_within_limits():
    for duration in (1, 2, 5, 10, 30):
        frames = video_service._ltx_frames(duration)
        assert frames % 8 == 1
        assert video_service.LTX_MIN_FRAMES <= frames <= video_service.LTX_MAX_FRAMES
    assert video_service._ltx_frames(10) == 121


def test_generate_runs_inference_with_image_conditioning(monkeypatch, tmp_path):
    image = tmp_path / "scene.png"
    image.write_bytes(b"not-a-real-image")
    out = tmp_path / "clip.mp4"
    captured: dict = {}

    monkeypatch.setattr(
        video_service,
        "ltx_status",
        lambda: {
            "available": True,
            "detail": "ready",
            "checkpoint": "/tmp/ltxv.safetensors",
        },
    )

    def fake_job(checkpoint, **kwargs):
        captured.update(kwargs)
        captured["checkpoint"] = checkpoint
        kwargs["output_path"].write_bytes(b"fake")

    monkeypatch.setattr(video_service, "_run_ltx_job", fake_job)
    monkeypatch.setattr(ffmpeg_service, "run", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        ffmpeg_service,
        "probe",
        lambda path: {"duration_sec": 5.0, "width": 1080, "height": 1920, "video_codec": "h264"},
    )

    info = video_service.generate(
        None,
        "ltx-video",
        image_path=image,
        out_path=out,
        duration_sec=5.0,
        width=1080,
        height=1920,
        prompt="the guard turns toward the glowing key",
    )

    assert captured["prompt"] == "the guard turns toward the glowing key"
    assert captured["image_path"] == image
    assert captured["checkpoint"] == "/tmp/ltxv.safetensors"
    assert captured["frames"] == 121
    assert captured["output_path"].name == "ltx.mp4"
    assert info["provider"] == "ltx-video"
    assert info["duration_sec"] == 5.0
    assert not any(out.parent.glob(".ltx-*"))


def test_failed_job_removes_its_temporary_workdir(monkeypatch, tmp_path):
    image = tmp_path / "scene.png"
    image.write_bytes(b"not-a-real-image")
    out = tmp_path / "clip.mp4"
    monkeypatch.setattr(
        video_service,
        "ltx_status",
        lambda: {
            "available": True,
            "detail": "ready",
            "checkpoint": "/tmp/ltxv.safetensors",
        },
    )

    def failing_job(checkpoint, **kwargs):
        kwargs["output_path"].write_bytes(b"partial")  # scratch clip on disk
        raise RuntimeError("sampling died")

    monkeypatch.setattr(video_service, "_run_ltx_job", failing_job)

    with pytest.raises(video_service.ProviderUnavailable, match="sampling died"):
        video_service.generate(
            None,
            "ltx-video",
            image_path=image,
            out_path=out,
            duration_sec=5.0,
            width=1080,
            height=1920,
            prompt="the guard turns",
        )

    assert not any(out.parent.glob(".ltx-*"))
    assert not out.exists()


def test_warm_worker_is_reused_between_clips(monkeypatch):
    started: list[str] = []
    fake = type("FakeWorker", (), {"poll": lambda self: None})()

    def fake_start(checkpoint):
        started.append(checkpoint)
        return fake

    monkeypatch.setattr(video_service, "_ltx_worker", None)
    monkeypatch.setattr(video_service, "_ltx_worker_key", None)
    monkeypatch.setattr(video_service, "_start_ltx_worker", fake_start)

    first = video_service._ensure_ltx_worker("/tmp/ltxv.safetensors")
    second = video_service._ensure_ltx_worker("/tmp/ltxv.safetensors")

    assert first is second is fake
    assert started == ["/tmp/ltxv.safetensors"]


def test_worker_handshake_waits_through_silence(monkeypatch):
    """A slow model load prints nothing for minutes; silence must not abort."""
    import os
    import threading
    import time

    read_fd, write_fd = os.pipe()

    def slow_ready():
        time.sleep(1.4)
        os.write(write_fd, b'{"ready": true}\n')
        os.close(write_fd)

    threading.Thread(target=slow_ready, daemon=True).start()
    stdout = os.fdopen(read_fd, "rb", buffering=0)
    worker = type("FakeWorker", (), {"stdout": stdout})()

    monkeypatch.setattr(video_service.job_service, "check_cancel", lambda: None)

    started = time.monotonic()
    assert video_service._read_worker_line(worker, timeout=10) == {"ready": True}
    assert time.monotonic() - started >= 1.2
    stdout.close()
