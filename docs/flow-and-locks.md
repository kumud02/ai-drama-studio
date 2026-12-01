# Guided flow, locks and lip sync

## The flow

Story Studio is one guided flow. Each project remembers where it is, and every
step can be revisited at any time.

| # | Step | Done when | Lock granularity |
|---|---|---|---|
| 1 | Story | a story version exists | `story` (the whole script) |
| 2 | Characters | every character has an approved reference image | `character:<id>` |
| 3 | Scenes | the story has scenes | `script` (scene text and dialogue) |
| 4 | Images | every scene has an approved image | `image:<scene>` |
| 5 | Video | every scene has an approved clip (or lip-synced clip) | `clip:<scene>` |
| 6 | Narration & lip sync | every scene has narration or subtitles | `narration:<scene>` |
| 7 | Soundtrack | a music bed is approved (optional) | `soundtrack` |
| 8 | Render | at least one export exists | — (renders are new files) |

`GET /api/projects/{id}/flow` returns each step with `done`, `locked`, `stats`,
`action`, plus `current` and `locks`. The UI renders it as a stepper: click any
step to jump, Back/Next to move, Refresh to re-read status. Panels and scene
sub-blocks are filtered per step with `body[data-flow-step=…]`, so the Scenes
step shows the text, Images/Video show media, and Narration shows audio.

Nothing is destroyed when you go back. Regeneration appends a new asset and the
old one stays until you delete it (or lock it).

## Locks

`PUT /api/projects/{id}/locks` with `{kind, target_id, locked}`. Kinds:
`script`, `story`, `character`, `image`, `clip`, `narration`, `soundtrack`.

- A lock never hides or deletes: it refuses changes with **HTTP 423** and a clear
  message.
- Locked assets are **read-only in the UI**, not just rejected on save: story inputs
  and *Save as new version*, character fields and their reference upload, scene text
  and dialogue, and the generate / approve / delete / upload controls for images,
  clips and narration are all disabled, with a short "locked" note on the card. The
  lock button itself stays active so it can be undone.
- A `script` (or `story`) lock covers the story text, scene text and dialogue; media
  assets use their own `image`, `clip` and `narration` locks per scene.
- Locking is enforced server-side in the routers, not only in the browser:
  story generate/save, character reference upload, image/clip generation,
  narration generate/upload, music generate/upload, approvals and deletes.
- Locks live in `asset_locks` in the project database; everything stays local.

## Lip sync

`app/services/lipsync_service.py` detects local engines and otherwise offers a
manual handoff. Nothing is installed automatically and no cloud service is used.

| Provider | State here | Meaning |
|---|---|---|
| `manual` | available | sync the clip yourself, import the MP4 |
| `wav2lip` | detected only if a checkout with checkpoints exists | command is shown, you run it |
| `sadtalker` | detected only if installed | command is shown, you run it |
| `rhubarb` | detected only if installed | viseme timings, not a video |

Flow: approve a clip and narration for the scene → **Prepare lip sync** (creates a
job, status `needs_manual_import`, with warnings if inputs are missing) → import
the synced MP4 → approve it. An approved `scene_lipsync` asset replaces the
`scene_clip` in `assembly_service` (durations, missing-clip checks and the render)
and counts toward the Video step.

## Engine inventory

`GET /api/projects/{id}/capabilities` lists what the machine can actually run:
text (Ollama + cloud + mock), images (Draw Things, mock, ComfyUI if running),
video (mock, LTX if detected), voice (mock, macOS `say`), lip sync, and FFmpeg.
The UI shows them as chips above the steps, with details on hover. Chips are
informational: a missing engine never blocks a step that has another one.

## What was verified

- `pytest`: flow ordering and `current`, story lock blocking regeneration and
  edits (423), the retired `scene` lock kind rejected (422), asset locks blocking their
  own asset and approve/delete, character and soundtrack locks, unknown kind → 422.
- Lip-sync job creation with warnings, MP4 import → `scene_lipsync` asset,
  non-video rejection, and assembly preferring the lip-synced clip (duration
  measured from the imported file).
- Browser: 8 steps render with statuses and engine chips; Story is the only visible
  panel at step 1; Images shows scene media + Draw Things; Narration shows the
  audio slots including Lip sync; an image lock persisted, disabled the generate
  button and was removable; **Prepare lip sync** produced an honest warning toast
  when no clip/narration was approved yet; no console errors.

Not verified: an actual lip-synced render (no lip-sync engine is installed here,
so the imported clips in tests are synthetic FFmpeg colour clips).

## Moving around the flow

Clicking a step in the stepper switches the visible panels **and scrolls the page to
that step's first panel**, keeping the position in the URL as `#step-<name>` so a
reload lands on the same step. Panels use `scroll-margin-top` so the sticky stepper
never covers the heading.

## Draw Things from anywhere

Draw Things draws automatically through `draw-things-cli` (manual handoff still
works), and its prompt builder is reachable from every image slot: each character card has a **Draw Things…** button (target `character`, that
character preselected) and each scene image slot has one (target `scene`, that scene
preselected). The builder opens **inline inside the card you clicked** — the page does
not jump — with a Close button that puts it back in its place, and it closes itself when
you switch steps. It keeps the generated prompt, negative prompt and settings sheet
ready to paste into Draw Things, and imports the finished PNG back into the project.

## Deleting generated assets

Every generated asset has a **Delete** button (character reference, scene image, clip,
lip-sync clip, narration) and it is disabled while that asset is locked. The flow bar
also has **Delete assets…**, which removes every generated asset for the project in
one go: locked assets are skipped and returned in `skipped_locked`, exported videos are
kept, and the endpoint accepts `?asset_type=` / `?scene_id=` to narrow the sweep
(`DELETE /api/projects/{id}/media`).

## Where the story is generated

Generating the story is part of the flow, not a toolbar above it. **Step 1 · Story**
contains the *Story brief*: the **Story idea or topic** text, story length, provider and
model, *Test provider* and *Generate story*. Editing the idea and pressing **Generate
story** saves the new idea to the project first, so the provider generates from the text
you just wrote. The brief hides on every other step and is disabled while the story lock
is on. The *Story* panel below it keeps the generated title, logline and synopsis for
editing and version history.

## AI console

Every model call is stored so you can inspect what the AI actually answered.
**AI console** (button under the project title) opens a small floating window over the
studio; drag its corner to resize, or use **Expand** for a near-full-screen view. Each
row shows the kind of call, provider and model, duration and timestamp; open a row to
read the exact request prompt and the raw response, and **Copy response** puts it on the
clipboard. The window refreshes every 4 seconds while open, **Clear** deletes the stored
calls for that project, and switching projects reloads the list.

Calls come from `GET /api/projects/{id}/story/ai-calls` (newest first, `?limit=` up to
200; `DELETE` the same path clears them). Story generation logs the prompt and the raw
answer for Ollama and cloud providers, including failures; *Test provider* logs its
result too. Mock generation and non-LLM engines (images, TTS, FFmpeg) are not AI text
calls and are not logged.

The generation job bar is hidden again whenever a poll ends in an error, so a job lost
to a server restart no longer leaves "Working…" on screen.

## Deletion is recoverable

Deleting a project no longer erases it. `DELETE /api/projects/{id}` marks the row with
`deleted_at` and **moves the whole project folder to `data/trash/<dir_name>`**; the
project disappears from the project list but keeps its story, assets and exports. The
home page shows a **Recently deleted** section with **Restore** and **Delete forever**:

- `GET /api/projects/trash` lists trashed projects.
- `POST /api/projects/{id}/restore` moves the folder back and clears `deleted_at`.
- `DELETE /api/projects/{id}/permanent` is the only operation that removes the folder,
  the row and the project's AI call log.

The delete dialog now says it moves the project to Trash instead of warning about
permanent removal.

## What the AI console logs

Story generation logs its prompt and raw answer; job-level calls are logged from
`job_service` for `scene_image`, `scene_clip`, `scene_voice` (narration),
`project_music`, `scene_sfx` and `lipsync`: provider, model, the prompt/request, the
produced file (with duration where known) and any error, plus how long the engine took.
Render/export jobs are FFmpeg work, not AI calls, and are not logged.

## The locked-script pipeline

**Continue pipeline →** (flow bar) forwards a locked script through the remaining
stages in one pass:

1. Locks the story if it is not locked yet.
2. Saves a **character prompt asset** per character (`character_prompt`, a `.md` file in
   `prompts/`, prompt stored on the asset). Re-running adds a new prompt version;
   each one has **Open / Regenerate / Delete** in the character card and is blocked by
   the character lock like any other asset. `POST /projects/{id}/characters/{cid}/prompt`.
3. Generates one image per scene using the image engine chosen in the scene card, then
   **auto-approves** it so the clip stage can run immediately. Locked scenes and images
   are skipped.
4. Generates a clip per scene with the available video engine (`/scenes/{id}/video`),
   skipping scenes that already have an approved clip or are locked.

The per-scene **Generate image / Regenerate image** and **Generate clip / Regenerate
clip** buttons use the same endpoints, so any single asset can be regenerated after the
sweep, and **Delete** removes it before the next run.

## Choosing the video engine

Each scene's clip card now has a **Video engine** selector (`select.video-select`) listing
every available video provider (`mock` and `ltx-video` are both detected here). The
selected value is sent as `provider` by the per-scene **Generate clip / Regenerate
clip** button and by the pipeline's clip stage, so switching the selector before running
either one changes which engine produces the clip.
