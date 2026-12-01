# Draw Things integration

Status: **automatic, via the official `draw-things-cli`** (manual handoff still available).

## What was verified on this Mac

Checked on 2026-11-29, DMG/App Store build, macOS 26.6.2, Apple Silicon (16 GB):

| Item | Value |
|---|---|
| App | `/Applications/Draw Things.app` |
| Version | `26.1123.0` (bundle `261123.0`) |
| `draw-things-cli` | **installed** `26.1128.0` via the Homebrew bottle (`brew install draw-things-cli`); no Swift build needed |
| Model folder | `~/Library/Containers/com.liuliu.draw-things/Data/Documents/Models` |
| Working image model | **`flux_2_klein_4b_q6p.ckpt`** (FLUX.2 [klein] 4B, 6-bit, 2.9 GB) — 88 s for 1088×1920 including load, 4 sampling steps |
| Crashes here | `z_image_turbo_1.0_q8p.ckpt` aborts inside the CLI's Metal backend (`Assertion failed: (aligned_ptr == bufptr), function mpgetbuffer, file ccv_nnc_mps.m, line 670`) at 14 % of sampling, at both 768×1344 and 1088×1920. Same error with FLUX at no point: it is model/backend-specific, not canvas size |
| gRPC / HTTP API server | off; not used — the CLI needs neither |

## How the app drives it

`image_service.generate(provider="draw-things")` runs one fixed-argv
`draw-things-cli generate --model <model> --prompt-file <file> --width <w>
--height <h> --seed <n> --disable-preview --output <file>`, using the model's own
recommended steps/CFG. Canvas is snapped to the CLI's 64 px grid (1080×1920 →
1088×1920) and cropped back to the project frame with FFmpeg. The exact prompt is
written next to the image as `<name>.prompt.txt` and stored on the media asset,
along with the model, seed and generated size. The model is chosen per image in
the UI (`Draw Things · FLUX.2 [klein] 4B` by default, Z Image Turbo when it works).

The prompt/settings modal and manual import remain for engines that cannot run
headless or for experimenting inside the app itself.

No URL scheme, AppleScript dictionary or Shortcuts action was assumed or used.

Note: the CLI's model catalogue, not a folder scan, decides the picker — it leaves
out text encoders such as `qwen_3_4b_q8p.ckpt` and unfinished downloads. The
unquantised bf16 Z-Image files used by the ComfyUI adapter are a separate path:
do not fit.

## How the integration works today

```
Project + stage (character / scene / location / prop / other)
  → GET /api/projects/{id}/image/prompt?target=…&scene_id=…&character_id=…
      builds a prompt from the chosen entity (see the stage table below)
  → user edits prompt / negative prompt / canvas / steps / guidance / seed / sampler / 1–2 images
  → POST /api/projects/{id}/image/jobs               (status: needs_manual_import)
      records the target, entity, prompt and a settings sheet
  → Copy prompt + settings into Draw Things, generate, export the image
  → POST /api/projects/{id}/image/import?target=…&filename=shot.png[&job_id=…]
      validates PNG/JPEG/WebP, size limit and that ffprobe can read real dimensions,
      stores it under the project (scenes/<scene>/… or concepts/…),
      registers the asset for the target (provider: draw-things-manual)
  → Approve to use it (scene still) or keep it as a character/concept reference
```

## Stages (what the project asks Draw Things for)

One panel per project covers every image phase instead of a scene-only button:

| Stage | Subject picker | Prompt is built from | Imported as |
|---|---|---|---|
| `character` | a character | style + name, role, appearance, clothing, personality; framed as a full-body reference sheet | `character_reference` linked to that character |
| `scene` | a scene | `media_service.build_image_prompt` (the same builder the mock and ComfyUI paths use) | `scene_image` |
| `location` | a scene | style, location, time of day; empty set, no people | `concept_image` |
| `prop` | a scene | style + scene title, product-style detail study | `concept_image` |
| `other` | whole project (or a scene for context) | style + project title + idea/action | `concept_image` in `concepts/` |

Every prompt stays editable; the prompt is only rebuilt when you change the stage or subject, or
press **Rebuild prompt**. Each scene card keeps a **Draw Things…** button that opens the same
panel with that scene selected, so the storyboard workflow is unchanged.

## Advanced settings

Draw Things exposes far more than this panel, so the panel mirrors the settings that matter for
reproducible stills and records every one of them on the job:

| Setting | Accepted here | Default |
|---|---|---|
| Canvas | 256–2048 px per side; 9:16, 16:9, 1:1 presets | 1080×1920 |
| Images | 1–2 per job | 1 |
| Steps | 1–150 | 8 (turbo models) |
| Guidance (CFG) | 0–30 | 1.0 |
| Seed | -1 (random) or 0–2³¹−1 | -1 |
| Sampler | free text, as named in Draw Things | Draw Things default |
| Negative prompt | free text | text, watermark, logo, extra fingers, distorted face, low quality, blurry |
| Model | optional label; files on disk are shown read-only | choose inside Draw Things |

Out-of-range values are rejected with `422` before a job exists. Every job stores a **settings
sheet**, and Copy puts the prompt, negative prompt and sheet on the clipboard, so Draw Things gets
exactly what the project recorded. When automatic generation is enabled these same fields become
the gRPC `GenerationConfiguration` values; the UI does not need to change.

Capabilities reported by `GET /api/projects/{id}/image/providers`:

```json
{
  "id": "draw-things",
  "installed": true,
  "version": "26.1123.0",
  "running": true,
  "api_port": null,
  "cli": null,
  "available": true,
  "mode": "manual-handoff",
  "capabilities": {
    "text_to_image": false,
    "negative_prompt": true,
    "progress": false,
    "model_listing": false,
    "manual_import": true
  }
}
```

`model_listing: false` is deliberate: the app lists base model files that exist on
disk for guidance, but it cannot select a model inside Draw Things, so the selector
is not presented as functional.

## Limitations

- Generation itself is done by you in Draw Things; there is no automatic progress and
  the job status is `needs_manual_import` until the image is imported.
- No character-consistency features (reference images, inpainting) are wired; the
  installed models may support them, but that needs the gRPC path to be verified first.
- The app never copies files out of Draw Things' sandbox automatically; you export or
  save the image yourself.
- Dimension validation is a range check (256–2048 px). Draw Things rounds odd sizes
  internally, so the imported image's real dimensions are read with ffprobe and stored.

## Enabling automation later (needs your action)

1. Draw Things → Settings → Advanced → enable **API Server** (gRPC, port 7859) and note
   whether TLS is on.
2. Decide on a client: a Python gRPC + FlatBuffer client (for example the third-party
   `drawthings-py` package) or the `draw-things-cli` binary.
3. Then the adapter can switch `mode` to `automatic`, implement `text_to_image`,
   progress from the response stream, and model selection through the same
   `ImageProvider` seam. The UI already reads `mode` and capabilities, so it will
   show the automatic controls only when they are real.

## Sources

- Draw Things community repo (gRPC server, protobuf service):
  https://github.com/drawthingsai/draw-things-community
- `imageService.proto` details and request fields:
  https://github.com/ianscrivener/drawthings-grpc-api-sample/blob/main/DrawThings_gRPC_Protocol.md
- gRPC endpoint summary and FlatBuffer note:
  https://github.com/funkatron/dts-utils/blob/main/DRAW-THINGS-GRPC-API.md
- `draw-things-cli` announcement (Homebrew install command):
  https://releases.drawthings.ai/p/draw-things-cli-local-media-generation
- Third-party Python client that documents enabling the app's API server:
  https://pypi.org/project/drawthings-py
