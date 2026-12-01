"""Automatic lip-sync: engine detection and the Wav2Lip subprocess contract."""

from pathlib import Path

import pytest

from app.services import job_service, lipsync_service


def _checkout(root: Path) -> Path:
    checkout = root / "Wav2Lip"
    (checkout / "checkpoints").mkdir(parents=True)
    (checkout / "checkpoints" / "wav2lip_gan.pth").write_bytes(b"weights")
    (checkout / "inference.py").write_text("# wav2lip")
    return checkout


def test_auto_mode_needs_checkout_runner_and_python(monkeypatch, tmp_path):
    checkout = _checkout(tmp_path)
    runner = tmp_path / "wav2lip_run.py"
    runner.write_text("# runner")
    monkeypatch.setattr(lipsync_service, "WAV2LIP_DIRS", (checkout,))
    monkeypatch.setattr(lipsync_service, "WAV2LIP_RUNNER", runner)
    monkeypatch.setattr(lipsync_service, "WAV2LIP_PYTHON", "/usr/bin/false")
    monkeypatch.setattr(lipsync_service.shutil, "which", lambda name: "/usr/bin/python3")

    engine = lipsync_service._wav2lip()

    assert engine["available"] is True
    assert engine["mode"] == "auto-run"
    assert engine["checkout"] == str(checkout)

    # Without the runner the app falls back to the manual handoff.
    monkeypatch.setattr(lipsync_service, "WAV2LIP_RUNNER", tmp_path / "gone.py")
    assert lipsync_service._wav2lip()["mode"] == "manual-command"


class _Process:
    def __init__(self, returncode: int, stdout: str, stderr: str = ""):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


def test_run_wav2lip_registers_the_synced_file(monkeypatch, tmp_path):
    checkout = _checkout(tmp_path)
    monkeypatch.setattr(lipsync_service, "WAV2LIP_DIRS", (checkout,))
    monkeypatch.setattr(lipsync_service, "WAV2LIP_PYTHON", "/usr/bin/python3")
    monkeypatch.setattr(lipsync_service.shutil, "which", lambda name: "/usr/bin/python3")
    captured: dict = {}

    def fake_run(args, **kwargs):
        captured["args"] = args
        outfile = Path(args[args.index("--outfile") + 1])
        outfile.write_bytes(b"synced")
        return _Process(0, '{"ok": true, "path": "%s", "checkpoint": "wav2lip_gan.pth"}' % outfile)

    monkeypatch.setattr(job_service, "run_process", fake_run)
    clip = tmp_path / "clip.mp4"
    clip.write_bytes(b"video")
    audio = tmp_path / "dialogue.wav"
    audio.write_bytes(b"pcm")
    out = tmp_path / "synced.mp4"

    info = lipsync_service.run_wav2lip(clip, audio, out)

    args = captured["args"]
    assert args[args.index("--checkout") + 1] == str(checkout)
    assert args[args.index("--face") + 1] == str(clip)
    assert args[args.index("--audio") + 1] == str(audio)
    assert info["provider"] == "wav2lip"
    assert info["checkpoint"] == "wav2lip_gan.pth"
    assert out.is_file()


def test_run_wav2lip_reports_engine_failure(monkeypatch, tmp_path):
    checkout = _checkout(tmp_path)
    monkeypatch.setattr(lipsync_service, "WAV2LIP_DIRS", (checkout,))
    monkeypatch.setattr(lipsync_service, "WAV2LIP_PYTHON", "/usr/bin/python3")
    monkeypatch.setattr(lipsync_service.shutil, "which", lambda name: "/usr/bin/python3")
    monkeypatch.setattr(
        job_service,
        "run_process",
        lambda *a, **k: _Process(4, '{"ok": false, "error": "no face detected"}'),
    )

    with pytest.raises(lipsync_service.LipsyncError, match="no face detected"):
        lipsync_service.run_wav2lip(tmp_path / "clip.mp4", tmp_path / "a.wav", tmp_path / "o.mp4")


def test_run_wav2lip_refuses_when_nothing_is_installed(monkeypatch, tmp_path):
    monkeypatch.setattr(lipsync_service, "WAV2LIP_DIRS", (tmp_path / "nothing",))
    monkeypatch.setattr(lipsync_service, "WAV2LIP_PYTHON", "")

    with pytest.raises(lipsync_service.LipsyncError, match="not installed"):
        lipsync_service.run_wav2lip(tmp_path / "c.mp4", tmp_path / "a.wav", tmp_path / "o.mp4")
