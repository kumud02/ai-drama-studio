"""Wan 2.1 adapter: frame maths, detection and the subprocess contract."""

from pathlib import Path

import pytest

from app.services import ffmpeg_service, job_service, video_service


def test_frames_follow_the_four_k_plus_one_rule():
    assert video_service._wan_frames(5.0) == 81
    for duration in (1, 2, 3, 5):
        frames = video_service._wan_frames(duration)
        assert (frames - 1) % 4 == 0
        assert 5 <= frames <= 81
    # Longer scenes are capped: Wan's 1.3B take is five seconds.
    assert video_service._wan_frames(30) == 81


def test_status_is_unavailable_without_a_checkout(monkeypatch, tmp_path):
    monkeypatch.setattr(video_service, "WAN_ROOT", tmp_path)
    monkeypatch.setattr(video_service, "WAN_PYTHON", tmp_path / "missing" / "python")
    monkeypatch.setattr(video_service, "WAN_RUNNER", tmp_path / "wan_i2v.py")
    monkeypatch.setattr(video_service, "WAN_CHECKPOINT", "Wan2.1-T2V-1.3B")

    status = video_service.wan_status()

    assert status["id"] == "wan-2.1"
    assert status["available"] is False
    assert "Wan2.1-T2V-1.3B" in status["detail"]


def test_status_detects_a_checkout_and_reports_its_mode(monkeypatch, tmp_path):
    root = tmp_path / "Wan2.1"
    checkpoint = root / "Wan2.1-I2V-14B-480P"
    checkpoint.mkdir(parents=True)
    (checkpoint / "model_index.json").write_text("{}")
    python = root / ".venv" / "bin" / "python"
    python.parent.mkdir(parents=True)
    python.write_text("#!/bin/sh\n")
    runner = tmp_path / "wan_i2v.py"
    runner.write_text("# runner")

    monkeypatch.setattr(video_service, "WAN_ROOT", root)
    monkeypatch.setattr(video_service, "WAN_PYTHON", python)
    monkeypatch.setattr(video_service, "WAN_RUNNER", runner)
    monkeypatch.setattr(video_service, "WAN_CHECKPOINT", checkpoint.name)

    status = video_service.wan_status()

    assert status["available"] is True
    assert status["mode"] == "image-to-video"
    assert video_service.max_scene_seconds("wan-2.1") == 5.0


class _FakeProcess:
    returncode = 0
    stderr = ""

    def __init__(self, stdout: str):
        self.stdout = stdout


def test_generate_runs_the_worker_and_normalises_the_clip(monkeypatch, tmp_path):
    image = tmp_path / "scene.png"
    image.write_bytes(b"not-a-real-image")
    out = tmp_path / "clip.mp4"
    captured: dict = {}

    monkeypatch.setattr(
        video_service,
        "wan_status",
        lambda: {
            "available": True,
            "detail": "ready",
            "checkpoint": "/models/Wan2.1-T2V-1.3B",
            "mode": "text-to-video",
        },
    )

    def fake_run(args, **kwargs):
        captured["args"] = args
        output = Path(args[args.index("--output") + 1])
        output.write_bytes(b"fake-clip")
        return _FakeProcess('{"ok": true, "path": "%s"}' % output)

    monkeypatch.setattr(job_service, "run_process", fake_run)
    monkeypatch.setattr(ffmpeg_service, "run", lambda *a, **k: None)
    monkeypatch.setattr(
        ffmpeg_service,
        "probe",
        lambda path: {
            "duration_sec": 5.0,
            "width": 1080,
            "height": 1920,
            "video_codec": "h264",
        },
    )

    info = video_service.generate(
        None,
        "wan-2.1",
        image_path=image,
        out_path=out,
        duration_sec=5.0,
        width=1080,
        height=1920,
        prompt="slow push-in on the lamp",
    )

    args = captured["args"]
    assert "--checkpoint" in args and "/models/Wan2.1-T2V-1.3B" in args
    assert args[args.index("--prompt") + 1] == "slow push-in on the lamp"
    assert args[args.index("--frames") + 1] == "81"
    # Text-to-video does not pass the still frame; identity comes from the prompt.
    assert "--image" not in args
    assert info["provider"] == "wan-2.1"
    assert info["mode"] == "text-to-video"
    assert not any(out.parent.glob(".wan-*"))


def test_failed_worker_raises_and_cleans_up(monkeypatch, tmp_path):
    image = tmp_path / "scene.png"
    image.write_bytes(b"x")
    out = tmp_path / "clip.mp4"
    monkeypatch.setattr(
        video_service,
        "wan_status",
        lambda: {
            "available": True,
            "detail": "ready",
            "checkpoint": "/models/Wan2.1-T2V-1.3B",
            "mode": "text-to-video",
        },
    )

    class _BadProcess:
        returncode = 1
        stdout = '{"ok": false, "error": "CUDA out of memory"}'
        stderr = ""

    monkeypatch.setattr(job_service, "run_process", lambda *a, **k: _BadProcess())

    with pytest.raises(video_service.ProviderUnavailable, match="out of memory"):
        video_service.generate(
            None,
            "wan-2.1",
            image_path=image,
            out_path=out,
            duration_sec=5.0,
            width=1080,
            height=1920,
            prompt="x",
        )

    assert not out.exists()
    assert not any(out.parent.glob(".wan-*"))
