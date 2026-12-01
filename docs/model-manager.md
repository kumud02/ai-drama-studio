# Hardware-aware model manager

The **Models** button opens *Models & Performance*: what this Mac is, which
models it can actually run, and which model the app recommends for each task.
The catalogue comes from `app/services/model_registry.py`; the browser does not
hardcode model options.

## What is detected

`GET /api/models/hardware` reports the device type, chip, architecture, total
RAM, free and total disk space, macOS version, Metal support where it can be
detected, and the RAM profile:

| RAM | Profile |
|---|---|
| up to 8 GB | Lightweight Local AI |
| up to 16 GB | Compact Local AI |
| up to 24 GB | Compact & Small |
| up to 32 GB | Medium / High |
| up to 48 GB | High Quality |
| 64 GB+ | Full Quality |

Compatibility also uses the model's minimum RAM, its runtime and dependencies,
free disk space, and the space needed for a download plus temporary staging
(`download × 1.25`). RAM alone never decides.

## Registry entries

Every entry carries its category, provider, version, tier, quality, download and
installed size, RAM requirements, dependencies, runtime, hardware, resolutions,
clip limits, capabilities, install status and integration status.

`integration` is the honest gate:

- `integrated` — the app can invoke it through an existing adapter.
- `not_integrated` — catalogued but unusable here. Hailuo H3 (all four tiers),
  FLUX.3 [klein], MiniMax-H3-Image and Ming-Image 0.2 are in this state. Their
  sizes are vendor reference values (`size_is_estimate`), not verified downloads,
  and no "Install" action is offered.

Statuses shown to the user: Installed, Available, Setup required, Download
required, Insufficient storage, Needs more RAM, Not integrated.

## Tasks and recommendations

`GET /api/models/recommended?task=…` ranks compatible, integrated models by
installed state, quality, measured speed and storage. Tasks: `video_clip`,
`scene_image`, `character_reference`, `poster`, `text_design`,
`transparent_png`, `voice_over`, `story`.

A design-only task (poster, typography, transparent PNG) returns no model while
Ming-Image is not integrated, with that reason. Cinematic scene generation never
uses a typography model.

Video recommendations include Draft / Standard / High presets. On a 16 GB Mac
Standard targets a 576 px long side and High stays disabled; 1024 × 576 for
5-second clips is offered at 24 GB+. Nothing is applied to a project without the
user choosing it in the scene card.

## Storage and switching

`GET /api/models/storage-plan?model_id=…` returns the download, staging and
required space, the space a named replacement would free, free space after
installation, and blockers with the exact shortfall.

`POST /api/models/switch` returns the same plan. It never deletes anything, never
installs before downloading, and refuses a model whose integration does not
exist. Removal only ever happens after explicit confirmation in a future
installed-model flow; generated assets and projects are never part of it.

## Installation

`POST /api/models/{id}/install` only succeeds for an already-installed model. A
`not_integrated` model returns 409; an integrated model managed by its own app or
checkout (Draw Things, ComfyUI, LTX, Wan, Ollama) returns 409 with its setup
steps. The app does not download large models silently and does not pretend to
manage files it cannot verify.

## Benchmarks

Every successful image or clip job records provider, task, width, height,
frames, duration and time in `model_benchmarks` (schema migration 6). Estimates
are the median of matching local runs and show **Unknown** until a run exists;
they are never universal hardcoded numbers. Benchmark data stays in the local
database.

`GET /api/models/benchmarks` lists recent rows;
`GET /api/models/estimate?model_id=&kind=&width=&height=&frames=` returns the
median and sample count.

## Not covered

- Application-version rollback: the app has no release/version store, so there is
  nothing to roll back and no fake UI is shown.
- Automatic downloads, resume and integrity verification for vendor models: no
  model in this repository has a verified, licensed download source and runtime
  that the app could install.

## Generation defaults

Scene image and clip requests may leave `provider` (and `model`) empty. The
server then resolves the engine in this order:

1. the scene's saved override (`generation.scene.<id>.*`);
2. the project's saved default (`generation.default.*`);
3. the recommended compatible installed model for `scene_image` or `video_clip`.

Scene cards show that recommendation when neither the scene nor the project has
saved an engine, instead of falling back to whichever provider the browser lists
first. An explicit provider in a request still wins, so a scene card's choice is
never overridden. The **Use in project** button in the Models drawer writes only
the project defaults for the selected task; it never edits scene overrides and
never touches assets. In a batch, an approved image or clip is kept even when a
newly recommended engine differs, unless the user explicitly picks an engine.

A full production run sends no fixed image/video engine. The server resolves the
engine separately for every scene (scene override → project default →
recommendation), and reuses an existing approved/ready asset with the engine that
drew it, so starting production does not silently redraw finished work.
