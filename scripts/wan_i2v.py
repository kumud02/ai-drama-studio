"""Wan 2.1 image-to-video / text-to-video worker.

Runs one clip with the diffusers Wan pipelines and prints a single JSON line so
the app can read the result. Started by `video_service` as a subprocess, one
process per clip: Wan's 1.3B text-to-video model is small enough that reloading
it per scene is acceptable, and keeping it out of the API process means a bad
run cannot take the studio down.

    python scripts/wan_i2v.py --checkpoint ~/AI-Video-Studio/Wan2.1/Wan2.1-T2V-1.3B \
        --output clip.mp4 --prompt "slow push-in" --frames 81

A checkpoint whose folder name contains "I2V" is treated as image-to-video and
requires --image; anything else is text-to-video.
"""

from __future__ import annotations

import argparse
import json
import sys
import traceback
from pathlib import Path


def _mult16(value: int) -> int:
    return max(16, int(round(value / 16)) * 16)


def _frames(value: int) -> int:
    """Wan samples 4k+1 frames; the app asks for a length, not a frame count."""
    wanted = max(5, value)
    return ((wanted - 1) // 4) * 4 + 1


def main() -> int:
    parser = argparse.ArgumentParser(description="Wan 2.1 clip worker")
    parser.add_argument("--checkpoint", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--prompt", default="")
    parser.add_argument("--image", default="")
    parser.add_argument("--width", type=int, default=480)
    parser.add_argument("--height", type=int, default=832)
    parser.add_argument("--frames", type=int, default=81)
    parser.add_argument("--fps", type=int, default=16)
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--steps", type=int, default=30)
    args = parser.parse_args()

    checkpoint = Path(args.checkpoint).expanduser()
    output = Path(args.output).expanduser()
    output.parent.mkdir(parents=True, exist_ok=True)
    image_to_video = "i2v" in checkpoint.name.lower()

    try:
        import torch
        from diffusers.utils import export_to_video, load_image

        dtype = torch.bfloat16
        device = "mps" if torch.backends.mps.is_available() else "cpu"
        generator = torch.Generator(device="cpu").manual_seed(args.seed or 0)
        frames = _frames(args.frames)
        width, height = _mult16(args.width), _mult16(args.height)
        common = {
            "prompt": args.prompt.strip() or "a cinematic shot with natural motion",
            "num_frames": frames,
            "height": height,
            "width": width,
            "num_inference_steps": args.steps,
            "guidance_scale": 5.0,
            "generator": generator,
        }

        if image_to_video:
            if not args.image:
                raise SystemExit("This is an image-to-video checkpoint but no --image was given.")
            from diffusers import WanImageToVideoPipeline

            pipe = WanImageToVideoPipeline.from_pretrained(
                str(checkpoint), torch_dtype=dtype
            )
            pipe.to(device)
            video = pipe(image=load_image(args.image), **common).frames[0]
        else:
            from diffusers import WanPipeline

            pipe = WanPipeline.from_pretrained(str(checkpoint), torch_dtype=dtype)
            pipe.to(device)
            video = pipe(**common).frames[0]

        export_to_video(video, str(output), fps=args.fps)
        if not output.is_file():
            raise RuntimeError("diffusers wrote no MP4")
        print(
            json.dumps(
                {
                    "ok": True,
                    "path": str(output),
                    "frames": frames,
                    "fps": args.fps,
                    "mode": "image-to-video" if image_to_video else "text-to-video",
                }
            ),
            flush=True,
        )
        return 0
    except Exception as exc:  # noqa: BLE001 - reported to the app as one line
        print(
            json.dumps(
                {
                    "ok": False,
                    "error": f"{exc.__class__.__name__}: {exc}",
                    "trace": traceback.format_exc()[-1200:],
                }
            ),
            flush=True,
        )
        return 1


if __name__ == "__main__":
    sys.exit(main())
