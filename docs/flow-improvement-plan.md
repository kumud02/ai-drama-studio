# Studio Flow Improvement Plan

Source of truth for the guided-flow work. Keep this file updated as each phase
ships so the code and the plan stay together.

Last updated: 2026-11-30

## Goal

Make the story-to-film flow easier to understand, quicker to move through, and
less repetitive. The three rules for every change:

1. The flow bar tells the truth about what is actually left.
2. Editing is never lost, and generation never reads older text than the screen.
3. One action should do the work of many clicks whenever the result is safe.

## Current baseline (before Phase 1)

Observed on project `95b4ca93-50d6-4465-ad90-40186c8434e2`:

- 3 scenes, 2 characters, 5/8 dialogue lines tested.
- Render showed `✓` with 2 exports while Sound was the current step.
- `GET /flow` had its own `done` rules and ignored production's preflight.
- `flow-next-btn` blindly moved to the next tab; the backend's `blocked` flag
  was unused in `flow.js`.
- Scene and character fields stayed editable in read-only story mode, but
  `.save-bar` was hidden whenever `storyEditing` was false.
- Generating an image or clip did not save pending scene edits first.
- `persistDraft()` wrote a new story version even when the document was clean.

## Phase 1 — Truthful flow and saved edits (shipped)

### Flow readiness

- `GET /flow` now returns:
  - `preflight`: the same checks production uses (story, script lock, character
    voices, dialogue tested), including `total` and `remaining` counts.
  - `ready`: true only when every required step is current.
  - `next_action`: `{step, kind, label, detail}` — one CTA chosen by the backend.
  - per-step `ready`, `stale`, `note`, and `blocked_reason` fields.
- The flow bar now shows:
  - green `✓` only for a done and ready step;
  - amber `!` for done-but-not-ready (dialogue review, stale assets, old export);
  - red `!` for blocked steps;
  - a preflight summary in `#flow-next` (for example `Preflight 3/4 ...`).
- Render is no longer green merely because an export exists. It is amber when
  an earlier required step is open or the review is incomplete. The note names
  the first blocking step.
- `current` still advances through required steps, but casting voices is not
  skipped when references are already done, and an all-done project returns to
  the first step that still needs review.

### Next action

- `flow-next-btn` is labelled from the backend's `next_action`.
- `lock_script` is executed directly.
- Other actions open the exact step that owns the work; `review_dialogue`
  opens the project-wide untested-line list added in Phase 4.
- The old `gotoNextStep()` tab-increment behavior is gone.

### Save flow

- `.save-bar` is always visible when a story exists. It is enabled from the
  real dirty state (`studio.doc` vs `savedSignature`), not from story edit mode.
- Any scene/character field, dialogue row, cast checkbox or add/remove action
  reveals the same Save action.
- `persistDraft()` now returns without writing when the document is clean, so
  generation no longer creates an empty version per action.
- `persistBeforeGeneration(label)` saves pending edits before:
  - scene images, clips, refinements and Draw Things prompts;
  - character references and prompts;
  - narration, dialogue lines and character voice design/clone;
  - batch images, clips, voices and subtitles.
- If the script is locked while edits are pending, generation refuses and tells
  the user to save/unlock instead of reading the old version.

### Files touched

- `app/services/production_service.py` — shared `preflight()`.
- `app/routers/production.py` — uses the shared preflight.
- `app/routers/flow.py` — production-backed readiness, next action, stale render.
- `app/static/js/flow.js` — readiness UI and `runFlowNext()`.
- `app/static/js/story.js` — dirty-driven Save, persist-before-generation.
- `app/static/css/style.css` — review/stale/blocked step states, dirty save bar.
- `tests/test_flow.py` — preflight reuse, next action, stale export, character
  voice readiness.
- `tests/js/save_flow.test.js`, `tests/test_save_flow_js.py` — save visibility
  and persist-before-generation.
- `tests/js/flow_next.test.js`, `tests/test_flow_next_js.py` — Next executes the
  backend action.

### Verification

Run:

```bash
.venv/bin/python -m pytest tests/test_flow.py tests/test_production_preflight.py \
  tests/test_save_flow_js.py tests/test_flow_next_js.py tests/test_start_gate_js.py -q
bun test tests/js/save_flow.test.js tests/js/flow_next.test.js
bun build app/static/js/story.js --outfile=/tmp/story-check.js
bun build app/static/js/flow.js --outfile=/tmp/flow-check.js
```

Actual results on 2026-11-30:

- `pytest` focused set: 25 passed.
- `bun test` save/next set: 5 passed.
- `bun build app/static/js/story.js`: passed.
- `bun build app/static/js/flow.js`: passed.
- `GET /flow` on the live project now reports `current: sound`, preflight
  `3/4` with 3 untested lines, and `render.done: true` with `ready: false`,
  `stale: true`, `note: "Sound & subtitles not ready"`.

The live project was left in this state intentionally; it is the useful
regression case for the new readiness rules.

### Unrelated known failure

`tests/test_production_run.py::test_second_run_is_refused_while_one_is_active`
expects a 409, but `POST /production` intentionally re-attaches to an active run
and returns 202. Phase 1 did not change the start endpoint; this test expectation
conflicts with the endpoint's existing documented behavior.

## Phase 2 — Generation defaults and safer save semantics (shipped)

### Project and scene engines

- `GET/PUT /api/projects/{id}/generation-settings` stores image provider,
  image model, video provider and voice provider. Empty values fall back to the
  next level, so a scene override only needs the field it changes.
- Values live in the existing `project_settings` table under `generation.*`.
  They are not part of the screenplay, so changing an engine never marks the
  script dirty or creates a story version.
- Every scene image/video/voice picker starts from scene override → project
  default → preferred installed engine. Changing a picker saves the matching
  default or override immediately.
- The media bar's **Engine defaults** panel sets the project-wide image, clip
  and voice choices directly; scene pickers remain the per-scene override.
- Character reference pickers use the project image default; they do not create
  a scene override.
- A scene that switches image provider without naming a model uses that
  provider's default model, not the project's model for another engine.

### Batch scope

- The media bar has a `Batch:` scope selector: project defaults or each scene's
  saved choice.
- The batch provider note names the defaults (image, clip, voice) and whether
  the batch follows those defaults or each scene.
- Image, clip and voice batch requests accept per-scene `choices`; the server
  resolves each scene independently and rejects any engine that is not
  installed before starting the job.
- The job label and detail text say when a batch is using per-scene engines.
- Full production uses the project defaults for its image and video engines.

### Draft autosave

- Typing, dialogue edits and cast changes autosave to `story_drafts` after a
  short pause. A draft does not create a story version and does not invalidate
  generated assets.
- Loading a project restores a newer draft and labels it as restored. The Save
  action still writes an explicit version; "Discard draft" reloads the saved
  version.
- A real version save clears the draft. Generation and rewrite still use the
  saved version, so `persistBeforeGeneration()` continues to save a version
  first when the screen is dirty.
- Leaving the studio with unsaved edits warns; a draft is recovery, not a
  substitute for a deliberate version.

### Files touched

- `app/services/generation_settings.py` — defaults, scene overrides and merge.
- `app/routers/generation_settings.py` — read/write API and scene validation.
- `app/routers/media.py`, `app/routers/audio.py` — per-scene batch choices.
- `app/services/story_service.py` — version save clears the draft.
- `app/routers/stories.py` — draft read/write/discard endpoints.
- `app/database.py` — `story_drafts` table and schema version 8.
- `app/static/js/story.js` — engine persistence, batch scope, draft autosave.
- `app/static/js/pipeline.js` — production reads project defaults.
- `app/templates/index.html` — scope selector and discard-draft action.
- `tests/test_generation_settings.py` — settings, batch choices, drafts.

### Verification

Run:

```bash
.venv/bin/python -m pytest tests/test_generation_settings.py tests/test_flow.py \
  tests/test_production_preflight.py tests/test_save_flow_js.py \
  tests/test_flow_next_js.py tests/test_start_gate_js.py -q
bun test tests/js/save_flow.test.js tests/js/flow_next.test.js tests/js/start_gate.test.js
bun build app/static/js/story.js --outfile=/tmp/story-check.js
bun build app/static/js/pipeline.js --outfile=/tmp/pipeline-check.js
```

Actual results on 2026-11-30:

- Focused `pytest`: 32 passed.
- Bun interaction tests: 5 passed.
- Builds for `story.js`, `pipeline.js` and `flow.js`: passed.
- Live `GET /api/projects/{id}/generation-settings` returned empty defaults and
  no scene overrides; live `GET /story/draft` returned no document. The server
  restarted cleanly on schema version 8.
- Full `pytest` still has only the known production re-attach failure below.

## Phase 3 — One batch per asset class (shipped)

- Character references: "Generate missing references" draws every character
  without an approved sheet in one job; locked and finished characters are
  skipped, and one failed sheet does not discard the rest.
- Images/clips: the image and clip batches now go through
  `production_service.ensure_scene_image` / `ensure_clip`. A changed scene,
  character sheet, style or source image marks the old approved take stale
  before the replacement is made; an unchanged take is reused. Clip inputs now
  include camera and shot, so a current clip is genuinely current.
- Voice: "Voice missing lines" targets individual missing, stale or rejected
  dialogue takes across scenes, instead of skipping a whole scene once it has
  any take. Existing current takes are kept.
- Review queue in the production drawer lists ready assets across the project
  with image/video/audio previews, Approve, Reject, Go to scene, and an
  approve-all action that asks first.
- Step-level lock controls in the drawer: lock every approved character,
  image/clip, or sound asset, and unlock all asset locks at once.

Focused verification on 2026-11-30: `tests/test_phase3.py` 6 passed; the
existing media/flow/generation-settings tests 39 passed; Bun tests 7 passed;
JS builds passed. The full production re-attach failure below is unchanged.

## Phase 4 — One finish path (shipped)

### One Start

- The flow bar button is now **Production** and only opens the production
  drawer. The drawer's Start/Pause/Resume button is the single place that starts
  a full run; the scene checklist's scoped retries still resume one stage.
- The steps remain the manual editor: scene, image, clip and voice controls all
  work without starting production.

### Run summary

- `GET /production` now returns a `summary` for the latest run: generated,
  reused, skipped and failed counts, per-stage rows, elapsed seconds, and the
  run's final export when it produced one.
- Counts come from the persisted run log; progress notes, warnings and
  validation are excluded, so a reference draw is counted once, not twice.
- The drawer shows **Run summary** after a run stops. Completed runs with an
  export get **Open finished film**; failed/paused runs say they stopped before a
  film, and stage-only runs say they finished without a new export.

### Optional review cut

- **Preview** is renamed **Review cut** and marked optional. Its flow marker is
  `○`/`✓` instead of a step number, it is never chosen as the next required
  action, and the panel copy calls it an optional review cut.

### Untested dialogue review

- The dialogue check in preflight now includes one item per untested line:
  scene, line index, speaker, text and why it is untested (no take, screenplay
  changed, or accepted spoken text changed).
- The Script step has a **Review N untested lines** button and a project-wide
  list. Each row opens the exact scene and line, not just the current scene.
- The flow's review-dialogue action opens that same list.

### Verification

Focused verification on 2026-11-30: `tests/test_phase4.py` 4 passed; the Phase
4/preflight/flow set 26 passed; adding production-start and Phase 3 tests made
34 passed. Bun tests 7 passed; JS builds passed. The known production re-attach
failure below is unchanged.

## Known boundaries

- Generation actions still open their step; Phase 3 adds the safe one-click
  batches. Direct API production start remains possible outside the UI gate.
- Typing autosaves a story draft; explicit Save and persist-before-generation
  still write a version because generation reads the saved version.
- The media batch can follow each scene's engine; full production still takes
  one image engine and one clip engine for the run.
- The flow's `ready` combines production preflight and scene freshness; the
  production drawer remains the authority for a full run.
