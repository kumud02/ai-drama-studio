"""Image-to-video runner for the local LTX-Video 0.9.6 checkout.

The upstream `inference.py` moves T5-XXL, the 2B transformer and the VAE onto
one device. On a 16 GB Mac that exceeds the MPS allocator, so this runner:

  1. keeps T5 on the CPU and encodes prompts there,
  2. samples and decodes on MPS with the transformer + VAE only.

One-shot use (the app starts this per clip unless a warm worker is running):

    python ltx_i2v.py --prompt ... --image ... --checkpoint ... --config ...

Warm use (`--serve`) keeps T5 loaded and reads JSON jobs from stdin, so
consecutive clips only pay for prompt encoding and sampling. The worker exits
after `ADS_LTX_IDLE_SEC` (default 120 s) with no job, which releases T5 between
clip batches:

    {"prompt": ..., "image": ..., "output": ..., "height": 576, "width": 320,
     "frames": 33, "fps": 24, "seed": 42}
    -> {"ok": true, "output": "...", "seconds": 12.3}
"""

from __future__ import annotations

import argparse
import contextlib
import gc
import json
import os
import select
import sys
import time
from pathlib import Path

import imageio
import torch
import yaml
from safetensors import safe_open
from transformers import T5EncoderModel, T5Tokenizer

from ltx_video.inference import (
    calculate_padding,
    create_transformer,
    prepare_conditioning,
)
from ltx_video.models.autoencoders.causal_video_autoencoder import (
    CausalVideoAutoencoder,
)
from ltx_video.models.transformers.symmetric_patchifier import SymmetricPatchifier
from ltx_video.pipelines.pipeline_ltx_video import LTXVideoPipeline
from ltx_video.schedulers.rf import RectifiedFlowScheduler
from ltx_video.utils.skip_layer_strategy import SkipLayerStrategy

_SKIP_MODES = {
    "attention_values": SkipLayerStrategy.AttentionValues,
    "stg_av": SkipLayerStrategy.AttentionValues,
    "attention_skip": SkipLayerStrategy.AttentionSkip,
    "stg_as": SkipLayerStrategy.AttentionSkip,
    "residual": SkipLayerStrategy.Residual,
    "stg_r": SkipLayerStrategy.Residual,
    "transformer_block": SkipLayerStrategy.TransformerBlock,
    "stg_t": SkipLayerStrategy.TransformerBlock,
}


def load_setup(checkpoint: Path, config_path: Path) -> dict:
    """Load everything needed for prompt encoding, keeping T5 on the CPU."""
    config = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    if not checkpoint.is_file():
        raise SystemExit(f"LTX checkpoint not found: {checkpoint}")
    if not torch.backends.mps.is_available():
        raise SystemExit("MPS is not available; this runner is for Apple Silicon.")

    with safe_open(str(checkpoint), framework="pt") as handle:
        metadata = handle.metadata() or {}
    allowed_steps = json.loads(metadata.get("config", "{}")).get("allowed_inference_steps")

    scheduler = RectifiedFlowScheduler.from_pretrained(str(checkpoint))
    vae = CausalVideoAutoencoder.from_pretrained(str(checkpoint)).to(torch.bfloat16)
    tokenizer = T5Tokenizer.from_pretrained(
        config["text_encoder_model_name_or_path"], subfolder="tokenizer"
    )
    text_encoder = T5EncoderModel.from_pretrained(
        config["text_encoder_model_name_or_path"], subfolder="text_encoder"
    ).to(torch.bfloat16)

    encoder_pipeline = LTXVideoPipeline(
        tokenizer=tokenizer,
        text_encoder=text_encoder,
        vae=vae,
        transformer=None,
        scheduler=scheduler,
        patchifier=SymmetricPatchifier(patch_size=1),
        prompt_enhancer_image_caption_model=None,
        prompt_enhancer_image_caption_processor=None,
        prompt_enhancer_llm_model=None,
        prompt_enhancer_llm_tokenizer=None,
        allowed_inference_steps=allowed_steps,
    )
    return {
        "checkpoint": checkpoint,
        "config": config,
        "scheduler": scheduler,
        "vae": vae,
        "encoder": encoder_pipeline,
        "allowed_steps": allowed_steps,
        "device": torch.device("mps"),
    }


def release_encoder(setup: dict) -> None:
    """Free T5 before sampling on machines where it cannot coexist with it."""
    setup["encoder"] = None
    gc.collect()
    torch.mps.empty_cache()


DEFAULT_IDLE_SEC = 120.0
DEFAULT_TEXT_TOKENS = 256
# T5-XXL is 4.9B parameters on the CPU; every extra padded position costs a
# full forward pass through it, so only pad to a small multiple of what the
# prompt actually needs.
_TOKEN_QUANTUM = 8
_MIN_TEXT_TOKENS = 16


def idle_seconds() -> float:
    return float(os.environ.get("ADS_LTX_IDLE_SEC", str(DEFAULT_IDLE_SEC)))


def token_budget(encoder, prompt: str, negative: str, cap: int) -> int:
    """Tokens to pad to: the longer of prompt/negative, rounded up, capped.

    `encode_prompt` pads both the prompt and the negative prompt to
    `text_encoder_max_tokens` and runs T5 over every position, so the upstream
    default of 256 encodes far more padding than a clip prompt needs. The
    negative embeddings are padded to the prompt's length, so the budget must
    cover both texts. Tokenising the raw text can only over-count (the pipeline
    just strips it), which keeps the prompt from being truncated.
    """
    tokenizer = encoder.tokenizer
    longest = 0
    for text in (prompt, negative):
        ids = tokenizer(
            text.strip(),
            truncation=True,
            max_length=cap,
            add_special_tokens=True,
        ).input_ids
        longest = max(longest, len(ids))
    quantised = -(-longest // _TOKEN_QUANTUM) * _TOKEN_QUANTUM
    return min(cap, max(_MIN_TEXT_TOKENS, quantised))


def encode_prompt(
    setup: dict, prompt: str, negative: str, *, max_tokens: int | None = None
) -> tuple[torch.Tensor, torch.Tensor, torch.Tensor, torch.Tensor]:
    """Encode with the model's own preprocessing; T5 stays on the CPU."""
    encoder = setup["encoder"]
    if encoder is None:
        raise RuntimeError("The T5 encoder was released; create a new setup.")
    device = setup["device"]
    cap = max_tokens or int(os.environ.get("ADS_LTX_TEXT_TOKENS", DEFAULT_TEXT_TOKENS))
    tokens = token_budget(encoder, prompt, negative, cap)
    started = time.monotonic()
    # No gradient is needed for embeddings, and building a graph for a 4.9B
    # model on the way to sampling only costs memory and time.
    with torch.no_grad():
        encoded = encoder.encode_prompt(
            prompt=prompt,
            negative_prompt=negative,
            do_classifier_free_guidance=True,
            num_images_per_prompt=1,
            # Upstream moves masks to the target device while T5 stays where it
            # is, so encode on CPU and move the whole result once.
            device=torch.device("cpu"),
            text_encoder_max_tokens=tokens,
        )
    print(
        f"prompt tokens: {tokens} (cap {cap}), encoded in "
        f"{time.monotonic() - started:.1f}s",
        file=sys.stderr,
        flush=True,
    )
    return tuple(t.to(device) for t in encoded)  # type: ignore[return-value]


def _round_size(height: int, width: int, frames: int) -> tuple[int, int, int]:
    height = ((height - 1) // 32 + 1) * 32
    width = ((width - 1) // 32 + 1) * 32
    frames = ((frames - 2) // 8 + 1) * 8 + 1
    return height, width, frames


def sample_clip(
    setup: dict,
    embeds: tuple[torch.Tensor, torch.Tensor, torch.Tensor, torch.Tensor],
    *,
    image_path: Path,
    output_path: Path,
    height: int,
    width: int,
    frames: int,
    fps: int,
    seed: int,
) -> Path:
    """Load the transformer, sample on MPS, write an MP4, then unload it."""
    device = setup["device"]
    config = setup["config"]
    checkpoint = setup["checkpoint"]
    vae = setup["vae"]
    requested_h, requested_w = height, width
    height, width, frames = _round_size(height, width, frames)
    padding = calculate_padding(requested_h, requested_w, height, width)

    allowed_steps = setup["allowed_steps"]
    transformer = None
    pipeline = None
    try:
        transformer = create_transformer(str(checkpoint), config["precision"]).to(device)
        pipeline = LTXVideoPipeline(
            tokenizer=None,
            text_encoder=None,
            vae=vae.to(device),
            transformer=transformer,
            scheduler=setup["scheduler"],
            patchifier=SymmetricPatchifier(patch_size=1),
            prompt_enhancer_image_caption_model=None,
            prompt_enhancer_image_caption_processor=None,
            prompt_enhancer_llm_model=None,
            prompt_enhancer_llm_tokenizer=None,
            allowed_inference_steps=allowed_steps,
        )
        conditioning_items = prepare_conditioning(
            conditioning_media_paths=[str(image_path)],
            conditioning_strengths=[1.0],
            conditioning_start_frames=[0],
            height=height,
            width=width,
            num_frames=frames,
            padding=padding,
            pipeline=pipeline,
        )
        prompt_embeds, prompt_mask, negative_embeds, negative_mask = embeds
        generator = torch.Generator(device=device).manual_seed(seed)
        stg_mode = str(config.get("stg_mode", "attention_values")).lower()
        images = pipeline(
            height=height,
            width=width,
            num_frames=frames,
            frame_rate=fps,
            prompt=None,
            negative_prompt=None,
            prompt_embeds=prompt_embeds,
            prompt_attention_mask=prompt_mask,
            negative_prompt_embeds=negative_embeds,
            negative_prompt_attention_mask=negative_mask,
            num_inference_steps=int(config["num_inference_steps"]),
            guidance_scale=float(config["guidance_scale"]),
            stg_scale=float(config["stg_scale"]),
            rescaling_scale=float(config["rescaling_scale"]),
            skip_layer_strategy=_SKIP_MODES.get(
                stg_mode, SkipLayerStrategy.AttentionValues
            ),
            generator=generator,
            output_type="pt",
            conditioning_items=conditioning_items,
            is_video=True,
            vae_per_channel_normalize=True,
            image_cond_noise_scale=0.15,
            decode_timestep=float(config["decode_timestep"]),
            decode_noise_scale=float(config["decode_noise_scale"]),
            stochastic_sampling=bool(config.get("stochastic_sampling", False)),
            enhance_prompt=False,
        ).images

        pad_left, pad_right, pad_top, pad_bottom = padding
        bottom = images.shape[3] if pad_bottom == 0 else -pad_bottom
        right = images.shape[4] if pad_right == 0 else -pad_right
        images = images[:, :, :frames, pad_top:bottom, pad_left:right]

        output_path.parent.mkdir(parents=True, exist_ok=True)
        frames_np = images[0].permute(1, 2, 3, 0).cpu().float().numpy()
        frames_np = (frames_np * 255).astype("uint8")
        with imageio.get_writer(
            str(output_path), fps=fps, codec="libx264", quality=8
        ) as writer:
            for frame in frames_np:
                writer.append_data(frame)
    finally:
        # Unload sampling weights so T5 can stay resident for the next clip.
        pipeline = None
        transformer = None
        vae.to(torch.device("cpu"))
        gc.collect()
        torch.mps.empty_cache()
    return output_path


def run_job(setup: dict, params: dict) -> Path:
    prompt = str(params["prompt"]).strip()
    negative = str(params.get("negative") or "").strip()
    image_path = Path(params["image"])
    output_path = Path(params["output"])
    if not image_path.is_file():
        raise FileNotFoundError(f"Image not found: {image_path}")
    started = time.monotonic()
    embeds = encode_prompt(setup, prompt, negative)
    encoded = time.monotonic()
    sample_clip(
        setup,
        embeds,
        image_path=image_path,
        output_path=output_path,
        height=int(params.get("height", 576)),
        width=int(params.get("width", 320)),
        frames=int(params.get("frames", 33)),
        fps=int(params.get("fps", 24)),
        seed=int(params.get("seed", 42)),
    )
    print(
        f"encoded in {encoded - started:.1f}s, sampled in "
        f"{time.monotonic() - encoded:.1f}s",
        file=sys.stderr,
        flush=True,
    )
    return output_path


def serve() -> int:
    """Warm worker: load T5 once, then run JSON jobs from stdin."""
    parser = _parser()
    args = parser.parse_args()
    setup = load_setup(Path(args.checkpoint), Path(args.config))
    idle_sec = idle_seconds()
    print(json.dumps({"ready": True}), flush=True)
    print("warm worker ready (T5 on CPU)", file=sys.stderr, flush=True)

    while True:
        ready, _, _ = select.select([sys.stdin], [], [], idle_sec)
        if not ready:
            print(
                f"idle for {idle_sec:.0f}s; exiting to release T5",
                file=sys.stderr,
                flush=True,
            )
            return 0
        line = sys.stdin.readline()
        if not line:
            return 0
        line = line.strip()
        if not line:
            continue
        try:
            params = json.loads(line)
            # Library prints must never corrupt the one-line JSON protocol.
            with contextlib.redirect_stdout(sys.stderr):
                output = run_job(setup, params)
            response = {"ok": True, "output": str(output)}
        except Exception as exc:  # keep serving after a bad job
            response = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
        print(json.dumps(response), flush=True)
    return 0


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prompt")
    parser.add_argument("--image")
    parser.add_argument("--checkpoint", required=True)
    parser.add_argument("--config", required=True)
    parser.add_argument("--output")
    parser.add_argument("--height", type=int, default=576)
    parser.add_argument("--width", type=int, default=320)
    parser.add_argument("--frames", type=int, default=33)
    parser.add_argument("--fps", type=int, default=24)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument(
        "--negative",
        default="worst quality, inconsistent motion, blurry, jittery, distorted",
    )
    parser.add_argument("--serve", action="store_true")
    return parser


def main() -> int:
    parser = _parser()
    args = parser.parse_args()
    if not args.prompt or not args.image or not args.output:
        parser.error("--prompt, --image and --output are required for one-shot runs")

    height = ((args.height - 1) // 32 + 1) * 32
    width = ((args.width - 1) // 32 + 1) * 32
    frames = ((args.frames - 2) // 8 + 1) * 8 + 1
    print(f"Generating {width}x{height}x{frames} on mps", flush=True)

    setup = load_setup(Path(args.checkpoint), Path(args.config))
    embeds = encode_prompt(setup, args.prompt, args.negative)
    # One-shot runs have no next clip to warm, so free T5 before sampling.
    release_encoder(setup)
    sample_clip(
        setup,
        embeds,
        image_path=Path(args.image),
        output_path=Path(args.output),
        height=args.height,
        width=args.width,
        frames=args.frames,
        fps=args.fps,
        seed=args.seed,
    )
    print(f"Saved {args.output}", flush=True)
    return 0


if __name__ == "__main__":
    if "--serve" in sys.argv:
        sys.exit(serve())
    sys.exit(main())
