# AI Drama Studio

A local-first web app that takes a story idea to a finished short-form drama video:
story → scenes and dialogue → characters → images → clips → narration → subtitles → MP4
for YouTube Shorts, Instagram Reels and TikTok.

Everything runs on this Mac. No paid APIs, no cloud inference, no Docker, no Redis,
no PostgreSQL, and project content never leaves the machine.

## Documentation

- [`docs/api.md`](docs/api.md) — every HTTP route, plus Cancel/Reset for long jobs
- [`docs/flow-and-locks.md`](docs/flow-and-locks.md) — guided flow, locks, lip sync, engine inventory
- [`docs/draw-things-integration.md`](docs/draw-things-integration.md) — Draw Things CLI setup, models and prompt stages
- [`docs/story-providers.md`](docs/story-providers.md) — story providers, keys and costs
- [`docs/voice-over.md`](docs/voice-over.md) — narration, dialogue voice-over and subtitles
- [`docs/e2e-walkthrough.md`](docs/e2e-walkthrough.md) — one project from idea to export
- [`docs/model-manager.md`](docs/model-manager.md) — hardware detection, model registry, compatibility, benchmarks and safe storage planning
- [`docs/limitations.md`](docs/limitations.md) — known limitations

## Status

| Milestone | State |
|---|---|
| 1 — app shell, SQLite, project folders, dashboard | ✅ done |
| 2 — story workflow (Ollama + mock, versions, background jobs) | ✅ done, mock verified |
| 3 — characters, reference images, scene images, approvals | ✅ done (mock image engine) |
| 4 — clips, provider adapter, one heavy job at a time | ✅ done (mock clip engine) |
| 5 — narration, imported audio, subtitles | ✅ done (VoiceStudio dialogue lines, per-character voices; imports work) |
| 6 — FFmpeg assembly and MP4 export | ✅ done, verified with ffprobe |
| 7 — music bed, per-scene effects and side-chain ducking | ✅ done (local synth bed, auto-added when unscored) |
| 8 — Draw Things studio (character / scene / location / prop / concept, advanced settings, import) | ✅ done, manual mode verified |
| 9 — story providers (Ollama, ChatGPT/OpenAI, Gemini) with key discovery | ✅ done, needs API keys for cloud |
| 10 — guided step flow, asset locks, lip-sync, engine inventory | ✅ done (Wav2Lip runs in-app when installed, manual handoff otherwise) |
| 11 — polish (duplicate, backup / import, storage view) | ✅ done |
| 12 — per-step flow, script-only Script step, scene preview page, collapsible panels | ✅ done |

A complete mock project currently renders to a real MP4: 1080×1920, H.264 + AAC +
`mov_text` subtitles, ~30 s for three 10-second scenes.

### Screens

- **Dashboard** — service status, project cards with stage, create / rename / duplicate /
  backup / archive / delete (double confirmation), importing a backup ZIP, and a
  **Storage** panel with the disk use of every project, the Trash and free space.
- **Story Studio** — a guided 7-step flow (**Story → Script → Characters → Images →
  Sound → Preview → Render**) with per-step status, Back/Next, and free jumping: any
  step can be revisited and any asset regenerated. Each step shows only its own slice
  of a scene card — Script is the screenplay and dialogue only (one scene at a time,
  chosen from a dropdown; location, camera, continuity and the image prompt fold into
  one **Scene details** block, and pictures, voice, effects and subtitles never appear
  there), Images is the pictures, Sound is the voices and subtitles — and every panel
  folds from its header. **Naturalize / correct dialogue…** on the Script step opens a
  modal that proposes an everyday spoken version per line, lets it be corrected and
  accepted, and leaves the screenplay itself untouched. Every step
  has a 🔓/🔒 lock, and the engine strip lists only the engines the current step can
  actually run (Story: Ollama + OpenAI; Images: Draw Things + ComfyUI; Video: LTX +
  mock clip; Sound: VoiceStudio + macOS say + the lip-sync handoff; Script/Preview: no
  engine; Render: FFmpeg).
  **Full production** lives in a right-hand drawer opened from its rail icon (the ring
  shows how much of the project is ready); the drawer holds one Start/Pause/Resume
  toggle plus Cancel, auto-approve, the open checks, a per-scene asset matrix and the
  run log, so it takes no room from the step panels. The toggle becomes Pause while the
  run is live and Resume once it is held or stopped. Progress stays a single percent +
  bar with "what runs next" and the step being rendered; the grouped open checks,
  per-scene progress, run log and run details each sit in their own collapsed section
  with a one-line summary. A run left "running" by a restart is settled as failed, and
  a fresh pass skips every asset whose inputs are already current. **Pre-flight** sits
  above Start and checks Story → Script locked → Character voices → Dialogue tested;
  every open row links to the step or action that fixes it. A fresh Start is blocked
  until the story exists and the script is locked, and the blocked button names the
  fix; resuming a run is not re-gated. **Dialogue tested** counts only takes made for
  the line's current screenplay and accepted spoken text, so re-accepting a line makes
  its old take untested. On the Script step each dialogue line has **▶** (voices it
  with its persona and plays the take, re-voicing only when the text changed) and **✎**
  (opens the naturalizer on that line with editable persona voice, emotion and speed,
  **Voice & test**, a test button and Accept), so the script can be locked once the
  dialogue sounds right. The AI console and production drawers are exclusive and
  close with Escape.
  Story generation offers **Ollama**, **OpenAI/ChatGPT**, **Google Gemini** and the mock;
  cloud providers stay disabled until their key is set and the panel states the cost.
  The **Story brief** (idea, visual style for the whole project, length, provider, model)
  is the form that generates the story; once a version exists it folds away and the
  story itself is shown read-only. **Edit story** makes the title, logline and synopsis
  editable and saving turns the new text into a story version that refreshes the script;
  **Regenerate story** reopens the brief so the idea, style and length can be improved;
  **Delete story** removes the story and every image, clip, voice, subtitle, character
  reference, draft and lock generated from its scenes (the project, style, music bed and
  past exports stay).
- **Characters** — profile fields plus reference image upload.
- **Images** — per scene: image (generate / regenerate / approve / delete) and a clip
  made from the approved image, plus lip sync (Wav2Lip in-app or a manual handoff).
- **Sound** — per scene: **dialogue voice-over** (one clip per line, spoken with that
  character's saved voice, with emotion, speed, start time and trim in/out) plus
  whole-scene narration (VoiceStudio, macOS `say`, or upload a recording) and
  **subtitles** (generate, edit as SRT, regenerate). One music bed for the project
  (generate from a mood or upload a track) and one sound effect per scene (ambience /
  whoosh / impact, or upload); the bed ducks under speech and effects.
- **Preview** — one scene finished before the final render: the same picture, speech,
  effect and music the export will use, with the subtitle cues drawn over the player.
  Voice can be switched between dialogue, whole-scene narration and none, the scene
  effect and music bed toggled per build, and each build is cached by its options and
  takes. The **Timeline** fold moves a line's start or trims its take (the change is
  saved through the same dialogue endpoint the scene cards use), and the **Lip sync**
  fold prepares or imports a synced clip. A scene with no clip, or a preview whose
  timings changed, says so instead of showing a stale mix. It is optional and never
  blocks Next.
- **Final assembly** — renders every approved clip in story order with dialogue,
  subtitles, the scene effects and the music bed, lists past exports with a player and
  a download link. An export always carries a bed: if no track is approved, one is
  synthesized from the project style for that render. A render whose audio would be
  silent, or whose narration is longer than its clip, fails with an explanation
  instead of shipping a mute or cut film. The per-render scratch folder is deleted
  after a successful export.

## Mock mode (how the app is being built out)

Development runs on mock providers so the whole pipeline works before large models are
wired in. Jobs, statuses, versions, approvals, storage and exports are all real.

| Piece | Mock behaviour |
|---|---|
| Story model `mock` | Fixed sample story in the project's language (English or Nepali), trimmed to the requested scene count |
| Image provider `mock` | FFmpeg gradient placeholder, 1080×1920, colour derived from the prompt |
| Clip provider `mock` | H.264 clip from the approved image, `target_duration ÷ scenes` (max 10 s) |
| Voice provider `mock` | **Silent** WAV with realistic timing, so audio/subtitle/export flow can be built |
| Subtitles | Follow each line's voice start and trimmed length; scenes with no line takes split their text evenly |
| Music provider `pad-synth` | Synthesised pad (three stacked sines, slow tremolo, fades); the mood text picks the root note. Real audible audio, so it is used in every export (`mock` is accepted as its old id) |
| SFX provider `pad-synth` | Synthesised `ambience`, `whoosh` or `impact` from filtered noise |

Real engines: **Draw Things** draws images automatically through its official
`draw-things-cli` (FLUX.2 [klein] 4B, 6-bit, by default), **ComfyUI** draws with a fast
checkpoint or the heavier bf16 Z-Image graph, and **LTX-Video 0.9.6** animates an
approved image into a clip on Apple Silicon. **VoiceStudio** (bundled OmniVoice,
600+ languages including Nepali) speaks dialogue line by line with a designed or
cloned voice per character; it starts automatically on the first line.

## Image engines

| Provider | Mode | Notes |
|---|---|---|
| `draw-things` | **automatic (CLI)** | `brew install draw-things-cli`, then the app runs one CLI process per image using Draw Things' own inference stack. Default model `flux_2_klein_4b_q6p.ckpt`: 1088×1920 in ~88 s including load, 4 steps. Model is chosen per image (`flux_2_klein_4b_q6p`, `z_image_turbo_1.0_q8p`). If the Metal backend aborts with the ccv `mpgetbuffer` assertion after sampling, the app retries once at 75% of the canvas (still on the 64 px grid, then scales the frame back) and reports a clear Draw Things/Metal error only if that also crashes. The prompt/settings modal and manual import remain for hand-rendering. |
| `comfyui` | automatic | Per-image choice between a fast checkpoint (`sd_xl_turbo_1.0_fp16.safetensors`, ~49 s) and bf16 Z-Image Turbo (8 steps; needs ~16 GB free and pages heavily on this 16 GB Mac). |
| `mock` | placeholder | FFmpeg gradient, instant, never the default. |

Every generated image stores its exact prompt on the media asset **and** as
`<image>.prompt.txt` next to the file, with the model, seed and generated size.

Draw Things details, the CLI flags and the Z Image Turbo Metal crash on this Mac are
in [`docs/draw-things-integration.md`](docs/draw-things-integration.md).

## Requirements

| Tool | Why | On this machine |
|---|---|---|
| Python 3.13 | backend | 3.13.18 |
| FFmpeg + ffprobe | mock media, assembly, export | 9.1 at `/opt/homebrew/bin` |
| Ollama (optional) | real story generation | 0.40.19 on `127.0.0.1:11434` |

## Start / stop

Run from this project folder:

```bash
./scripts/start.sh      # http://127.0.0.1:8000 (background)
./scripts/stop.sh
```

Server output goes to `logs/server.log`; it rotates at 10 MB while the server runs
(checked every 30 s), keeping `server.log.1`–`server.log.3`.

Foreground (Ctrl+C to stop):

```bash
.venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Loopback only, no login — a single-user desktop tool. A request whose `Host` is not
`127.0.0.1` or `localhost`, or that carries a foreign `Origin`, is refused with **403**,
so another website cannot drive the app through the browser.

## Configuration

Every setting has a working default; copy `.env.example` to `.env` to change one:
`ADS_HOST`, `ADS_PORT`, `ADS_OLLAMA_URL`, `ADS_OLLAMA_TIMEOUT`, `ADS_COMFYUI_URL`,
`ADS_VOICESTUDIO_URL`, `ADS_SAY_VOICE`, `ADS_MAX_UPLOAD_MB`, `ADS_DATA_DIR`.

Story providers add `OPENAI_API_KEY`, `OPENAI_MODEL`, `OPENAI_BASE_URL`,
`GEMINI_API_KEY`, `GEMINI_MODEL`, `GEMINI_BASE_URL` and `ADS_CLOUD_TIMEOUT`. Keys live
only in `.env` or the environment: they are never returned by the API or stored in the
database.

### Story providers and what they cost

| Provider | Cost | Notes |
|---|---|---|
| `ollama` | **free** | Runs on this Mac. Models are discovered from what you have pulled. |
| `gemini` | **free tier** | Google AI Studio key includes a rate-limited free tier. `gemini-2.5-flash` by default (2.0-flash is retired for new keys). |
| `openai` | paid | **The OpenAI API has no free tier** and a ChatGPT subscription does not include API access. |
| `mock` | free | Fixed sample story, no model or key. |

Because `OPENAI_BASE_URL` is configurable, any OpenAI-compatible endpoint (for example
Groq or OpenRouter free models) can be used by pointing that URL at it; the app does not
name those services because they are not tested here.

## Tests

```bash
./scripts/check.sh                        # everything: pytest + Bun JS tests + ruff
.venv/bin/python -m pytest -m "not slow"  # fast loop: no FFmpeg renders, exports or full runs
.venv/bin/python -m pytest                # full suite (the flow/save/start JS tests need Bun)
```

## Layout

```
app/
  main.py               app factory; startup fails jobs orphaned by a restart
  config.py             settings (.env support)
  database.py           SQLite schema + ordered migrations (PRAGMA user_version)
  models/project.py     project schemas + workflow stages
  models/story.py       story/scene/character schema + requests
  routers/              HTTP only: system, projects, stories, media, audio, dialogue,
                        images, lipsync, exports, preview, production, flow,
                        generation settings, jobs
  services/
    ollama_service.py   model discovery + connectivity test
    story_service.py    prompt, JSON parse/repair, repeat-abort retry, versions, mock stories
    production_service.py    fingerprints, preflight, validation, run records
    production_stages.py     the eight-stage runner: references through export
    scene_media_service.py   scene images and clips, prompt-to-frame reuse
    character_image_service.py character reference sheets
    narration_service.py     scene voice-over, subtitles and music bed
    voice_profile_service.py character and narrator voice profiles
    render_service.py        final render, verification and job progress
    image_service.py    ImageProvider: mock (FFmpeg) + ComfyUI (Z-Image / checkpoint)
    video_service.py    VideoProvider: mock (FFmpeg) + LTX-Video image-to-video
                        + Wan 2.1 (experimental, T2V 1.3B or I2V checkpoints)
    tts_service.py      TTS: VoiceStudio (voice design/clone, emotions, dialogue lines),
                        macOS say (no Nepali voice), mock silence
    sound_service.py    music bed + per-scene SFX, synthesised mock providers
    subtitle_service.py SRT building and validation
    assembly_service.py per-scene segments, concat, subtitle mux, ffprobe validation
    media_service.py    asset rows, approvals, every image prompt, stage advance
    ffmpeg_service.py   safe subprocess runner, ffprobe, frame sizes
    job_service.py      one heavy job at a time, stale-job recovery
    storage.py          project folders, slugify, traversal guards
    project_admin.py    duplicate, backup ZIP / import, storage report
  static/js/story/      Story Studio ES modules (entry: static/js/story.js)
  static/ templates/    dashboard + Story Studio / Scene Studio / assembly UI
data/
  app.db
  projects/<slug>-<id>/story|characters/references|scenes/scene-00N|audio|exports
scripts/  tests/
```

Project folders are named from a sanitised title plus a short id and never change, so
renaming cannot break asset paths. Every path is resolved and checked to stay inside
`data/projects`.

## API

Every route, its request shape and the job bar's **Cancel** / **Reset** behaviour are in
[`docs/api.md`](docs/api.md). FastAPI serves the same reference interactively at
`http://127.0.0.1:8000/docs` (OpenAPI JSON at `/openapi.json`).

## Workflow stages

`DRAFT → STORY_READY → CHARACTERS_READY → SCENES_READY → IMAGES_READY →
VIDEO_CLIPS_READY → AUDIO_READY → RENDERING → COMPLETED`

Stages advance automatically: images when every scene has an approved image, clips when
every scene has an approved clip, audio when every scene has narration **or** subtitles,
then `RENDERING` → `COMPLETED` on a successful export.

## Copies, backups and storage

A project is a row in SQLite plus a folder on disk; both travel together.

- **Duplicate** copies the folder and every content record (story versions, media
  assets, speech settings, dialogue drafts and accepted lines, chunk edits, voice
  profiles) into a new id and folder. The copy is independent and unlocked, so it
  can be edited freely; job history, production runs, AI call logs and asset locks
  stay with the original.
- **Backup** downloads one ZIP: `manifest.json` (the project row and those content
  tables) plus `files/…`, the project folder byte for byte. Text is deflated,
  media is stored as-is, so a backup of a finished film is roughly the size of the
  film.
- **Import backup** always creates a new project, never overwriting one. Members
  must live under `files/`, contain no `..`, absolute paths or symlinks, and the
  archive is size-capped, so a hand-made ZIP cannot write outside the project
  folder.
- **Storage** reports bytes and file counts per project (video, audio, images,
  other), the Trash, the database and free disk space. Measuring is a plain
  folder walk on this Mac; nothing leaves the machine.

## Nepali dialogue naturalizer

An optional review stage between the approved screenplay and speech synthesis.
It never rewrites the screenplay: a proposal is stored in `dialogue_drafts` and
the reviewer accepts, edits or keeps the original line. Story prompts already ask
for dialogue in its final spoken form; the Script step's **Naturalize / correct
dialogue…** modal (also available inline on the Sound step) is where a local model's
variant is reviewed, corrected, accepted or dropped.

- Rules and speaking-pattern templates: `app/prompts/nepali_naturalizer.txt`
  (editable; read on every call).
- Model: the project's last story model when it is an installed Ollama model,
  otherwise the best-ranked installed one; the review panel has a dropdown.
- `Prepare` normalizes the accepted text (NFC, invisible characters, smart
  quotes, spacing), applies the project's pronunciation dictionary, suggests
  Nepali spoken forms for numbers/units and flags English tokens. Suggestions are
  never applied automatically. The dictionary is `pronunciation.json` inside the
  project folder (`GET/PUT /api/projects/{id}/dialogue/pronunciation`).
- Accepted lines are voiced instead of the screenplay line, split into chunks of
  at most `chunk_chars`; chunk clips are cached by text + voice + provider +
  settings, so re-taking a line only speaks the chunks that changed, and a single
  chunk can be re-taken and previewed.
- Each chunk's text is editable for audio only (`PUT/DELETE
  /dialogue/{scene}/lines/{line}/chunks/{n}`). An edit stores the prepared chunk
  text it replaces, so it is ignored — never spoken — once that chunk no longer
  exists. The approved line, subtitles and screenplay are unchanged, and only
  the edited chunk is re-spoken.
- Pause profile per project: silence inside a line (default 220 ms), between
  lines (default 300 ms), max chunk characters (default 180) —
  `GET/PUT /api/projects/{id}/dialogue/settings`. Line pauses feed both the
  timeline layout and the scene-length calculation.
- Subtitles and the exported SRT use the accepted spoken text.
- Scene audio: `POST /scenes/{id}/audio/assemble` places the approved line takes
  at their fitted starts and sums them into one WAV (`scene_audio` asset). It is
  reused when the takes, trims and pause profile are unchanged;
  `GET /scenes/{id}/audio` returns it, and the voice panel has Assemble /
  Re-assemble with a player. Nothing is deleted: older takes stay on disk.
- Loudness normalization (EBU R128, −16 LUFS) is an off-by-default toggle on
  the scene-audio card. It runs on the assembled track only, never on the
  source takes, and is part of the reuse key, so toggling it re-assembles.
- Each provider reports what it can actually do (`capabilities`: speed,
  emotion presets, inline cues, cloning, voice design, style prompts,
  chunking). The UI only offers controls the selected engine honours;
  VoiceStudio has no free style prompt, because `--instruct` accepts only
  voice-design attributes.
- A proposal whose line changed is marked stale and cleared; a proposal whose
  line was removed is deleted, so nothing old is shown or voiced.

Endpoints (all project-scoped): `GET /dialogue` (review board, settings and
models), `POST /dialogue/naturalize`, `POST /dialogue/accept`,
`POST /dialogue/reject`, `POST /dialogue/prepare`,
`GET /dialogue/{scene}/lines/{line}/chunks/{n}/audio`, and the settings and
pronunciation routes above. Voice generation reuses
`POST /scenes/{id}/lines` with `chunk_indexes` for a partial re-take.

Language engine limits: VoiceStudio exposes fixed emotion presets (mapped to
inline tags), `speed` and punctuation pauses; it has no free style prompt, so
the panel states which controls are real. Naturalness still needs a listener.

## Known limitations

Engine and quality caveats (ComfyUI, LTX-Video, Wan 2.1, lip sync, Draw Things, voice,
subtitles, music, story quality, in-memory jobs) are in
[`docs/limitations.md`](docs/limitations.md).


