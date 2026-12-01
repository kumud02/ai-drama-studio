from pathlib import Path

import pytest

from app.config import Settings
from app.services import image_service


def test_workflow_matches_the_z_image_turbo_template():
    workflow = image_service.z_image_workflow(
        prompt="a dusty bus stand at night", width=1088, height=1920, seed=1234
    )
    kinds = {node["class_type"] for node in workflow.values()}
    assert kinds == {
        "UNETLoader",
        "CLIPLoader",
        "VAELoader",
        "ModelSamplingAuraFlow",
        "CLIPTextEncode",
        "ConditioningZeroOut",
        "EmptySD3LatentImage",
        "KSampler",
        "VAEDecode",
        "SaveImage",
    }

    sampler = workflow["3"]["inputs"]
    assert sampler["steps"] == 8
    assert sampler["cfg"] == 1.0
    assert sampler["sampler_name"] == "res_multistep"
    assert sampler["scheduler"] == "simple"
    assert sampler["seed"] == 1234

    # Z-Image's text encoder is the qwen3-4b file loaded as "lumina2".
    assert workflow["30"]["inputs"]["type"] == "lumina2"
    assert workflow["30"]["inputs"]["clip_name"] == "qwen_3_4b.safetensors"
    assert workflow["28"]["inputs"]["unet_name"] == "z_image_turbo_bf16.safetensors"
    assert workflow["29"]["inputs"]["vae_name"] == "ae.safetensors"
    assert workflow["11"]["inputs"]["shift"] == 3.0
    assert workflow["13"]["inputs"] == {"width": 1088, "height": 1920, "batch_size": 1}
    assert workflow["27"]["inputs"]["text"] == "a dusty bus stand at night"


def test_latent_sizes_round_to_multiples_of_sixteen_and_cap_the_long_side():
    # 1080x1920 is generated at 720x1280 and upscaled to the project frame.
    assert image_service._latent_size(1080, 1920) == (720, 1280)
    assert image_service._latent_size(1920, 1080) == (1280, 720)
    assert image_service._latent_size(512, 512) == (512, 512)
    for width, height in ((1080, 1920), (1920, 1080), (512, 512), (300, 300)):
        gen_w, gen_h = image_service._latent_size(width, height)
        assert gen_w % 16 == 0 and gen_h % 16 == 0
        assert max(gen_w, gen_h) <= 1280


def test_offline_comfyui_reports_why_and_keeps_mock_available():
    settings = Settings(comfyui_base_url="http://127.0.0.1:9")
    ordered = image_service.providers(settings)
    providers = {p["id"]: p for p in ordered}
    # Real engines first, the placeholder last and never the default.
    assert ordered[-1]["id"] == "mock"
    assert providers["mock"]["available"] is True
    assert providers["mock"]["default"] is False
    assert providers["comfyui"]["available"] is False
    assert "not running" in providers["comfyui"]["detail"]


def test_comfyui_generation_fails_with_a_clear_message_when_offline(tmp_path):
    settings = Settings(comfyui_base_url="http://127.0.0.1:9")
    with pytest.raises(image_service.ProviderUnavailable) as excinfo:
        image_service.generate(
            settings,
            "comfyui",
            out_path=tmp_path / "image.png",
            width=1088,
            height=1920,
            seed_text="test",
            prompt="a test prompt",
        )
    assert "not running" in str(excinfo.value)
    assert not (tmp_path / "image.png").exists()


def test_mock_generation_still_writes_a_frame(tmp_path):
    settings = Settings()
    out = tmp_path / "mock.png"
    info = image_service.generate(
        settings, "mock", out_path=out, width=1080, height=1920, seed_text="seed"
    )
    assert (info["width"], info["height"]) == (1080, 1920)
    assert out.is_file()


def test_drawthings_size_snaps_to_the_cli_grid():
    assert image_service._drawthings_size(1080, 1920) == (1088, 1920)
    assert image_service._drawthings_size(1920, 1080) == (1920, 1088)
    for width, height in ((1080, 1920), (512, 512), (300, 700)):
        gen_w, gen_h = image_service._drawthings_size(width, height)
        assert gen_w % 64 == 0 and gen_h % 64 == 0


def test_drawthings_cli_uses_the_chosen_model_and_saves_the_prompt(tmp_path, monkeypatch):
    model = "z_image_turbo_1.0_q8p.ckpt"

    monkeypatch.setattr(
        image_service,
        "drawthings_status",
        lambda: {
            "id": "draw-things",
            "available": True,
            "mode": "cli",
            "cli": "/opt/homebrew/bin/draw-things-cli",
            "default_model": model,
            "models": [{"id": model, "name": "Z Image Turbo 1.0", "engine": "draw-things"}],
            "detail": "",
        },
    )
    calls: dict = {}

    class Finished:
        returncode = 0
        stdout = ""
        stderr = ""

    def fake_run_process(args, **kwargs):
        calls["args"] = args
        raw = Path(args[args.index("--output") + 1])
        raw.write_bytes(b"raw")
        return Finished()

    def fake_ffmpeg(args, **kwargs):
        Path(args[-1]).write_bytes(b"png")

    monkeypatch.setattr(image_service.job_service, "run_process", fake_run_process)
    monkeypatch.setattr(image_service.ffmpeg_service, "run", fake_ffmpeg)
    monkeypatch.setattr(
        image_service.ffmpeg_service, "probe", lambda path: {"width": 1080, "height": 1920}
    )

    out = tmp_path / "scene.png"
    info = image_service.generate(
        Settings(),
        "draw-things",
        out_path=out,
        width=1080,
        height=1920,
        seed_text="seed",
        prompt="a quiet alley at night",
        model=model,
    )

    assert info["model"] == model
    assert info["provider"] == "draw-things"
    assert info["prompt_file"] == "scene.prompt.txt"
    assert (tmp_path / "scene.prompt.txt").read_text(encoding="utf-8").strip() == (
        "a quiet alley at night"
    )
    args = calls["args"]
    assert args[args.index("--model") + 1] == model
    assert args[args.index("--width") + 1] == "1088"
    assert args[args.index("--height") + 1] == "1920"
    assert "--prompt-file" in args and "--output" in args


def test_drawthings_cli_rejects_a_model_that_is_not_downloaded(tmp_path, monkeypatch):
    monkeypatch.setattr(
        image_service,
        "drawthings_status",
        lambda: {
            "id": "draw-things",
            "available": True,
            "mode": "cli",
            "cli": "/opt/homebrew/bin/draw-things-cli",
            "default_model": "one.ckpt",
            "models": [{"id": "one.ckpt", "name": "One", "engine": "draw-things"}],
            "detail": "",
        },
    )
    with pytest.raises(image_service.ProviderUnavailable) as excinfo:
        image_service.generate(
            Settings(),
            "draw-things",
            out_path=tmp_path / "x.png",
            width=1080,
            height=1920,
            seed_text="s",
            prompt="p",
            model="missing.ckpt",
        )
    assert "missing.ckpt" in str(excinfo.value)
