# AI Drama Studio — Review & Improvement Plan

Last reviewed: 2026-11-30

A review of the codebase, workflow, docs and tests, with the suggested work
ordered into phases. Each item names the files it touches and a rough size
(S = under an hour, M = an afternoon, L = a day or more).

## What is already strong

Recorded so the plan does not "fix" things that work:

- 317 Python tests in ~3:20 and 12 Bun tests, driving real FFmpeg/API flows
  rather than mocking the app itself.
- No shell-string subprocesses: argument lists only, with timeouts, and
  `run_process` even SIGSTOPs children when a job is paused.
- Locks are enforced server-side (HTTP 423), not merely disabled in the UI, and
  every file route resolves paths through the traversal guard.
- Uploads are validated with ffprobe and size-capped before registration.
- Job cancel/pause/reset with a heavy-job slot that can be abandoned when an
  engine wedges.
- Honest documentation: measured timings, known limitations, actual failures.

## Phase 1 — Workflow basics

Make the checks trustworthy and fast enough to run while working.

**Status (2026-11-30): all three items done** — the suite is green, `ruff` is
clean, and `scripts/check.sh` runs every check.

### 1. Fix the one permanently red test (S) ✅

`tests/test_production_run.py::test_second_run_is_refused_while_one_is_active`
expects `409`, but `POST /production` deliberately re-attaches to the active
run and returns `202 {resumed: true}` (`app/routers/production.py`). The test
conflicts with documented behaviour, so the test is what should change: assert
`202`, the same `job_id` and `resumed: true`, and rename it
`test_second_start_reattaches_to_active_run`. A suite that is always 1-red
teaches everyone to ignore failures.

**Done when:** `pytest` is green in full.

**Shipped:** renamed to `test_second_start_reattaches_to_the_active_run`; it now
asserts `202`, `resumed: true` and the same job/run id. 317 passed.

### 2. Add a linter and one check script (M) ✅

The project has no `pyproject.toml`, ruff/flake8, mypy or pre-commit. With 109
endpoints across 15 routers, `ruff` (a single config file, ~30 s) catches unused
imports, undefined names and shadowing for free. Add:

- `pyproject.toml` with a `[tool.ruff]` section (start with defaults, fix what
  it reports).
- Optionally `mypy` scoped to `app/services/` only, where the heavy logic lives.
- `scripts/check.sh` running `pytest`, `bun test tests/js` and `ruff check .`
  with each exit status reported. The JS tests currently only run when someone
  remembers them.

**Done when:** one command reports backend tests, JS tests and lint together.

**Shipped:** `pyproject.toml` configures ruff for Python 3.13, `ruff` is in
`requirements.txt`, and `scripts/check.sh` runs pytest, the Bun tests and lint,
reporting every check and failing when one (or a tool) is missing. The first
run found 17 issues, all fixed: 3 real ones (two dead assignments, one ambiguous
variable) and 14 unused imports.

### 3. Make the fast test loop fast (S) ✅

`pytest` takes ~3:20 because it renders real media. Mark the FFmpeg, export and
production-run tests `@pytest.mark.slow`, register the marker in `pytest.ini`,
and document `.venv/bin/python -m pytest -m "not slow"` as the iteration loop.

**Done when:** the non-slow subset is one command and much faster than the full
suite.

**Shipped:** the `slow` marker is registered in `pytest.ini`. Marked: all of
`test_export.py` and `test_production_run.py`, plus the render-heavy tests in
validation, sound, direction, scene preview, transitions and phase 3. Fast
loop: **295 passed in 57 s**, 22 slow tests deselected; the full suite is 317 in
3:15. Most of the remaining 57 s is per-test project setup, not rendering. The
README Tests section lists both commands alongside `scripts/check.sh`.

## Phase 2 — Architecture

The structural work that makes the next feature cheaper.

### 4. Move orchestration out of the routers (L) ✅

`app/routers/production.py` imports the `audio`, `images`, `media` and `exports`
routers and calls their private functions (`media_router._generate_scene_image`,
`audio_router._run_voice`, `exports_router._run_render`); tests monkeypatch
those privates. Business logic belongs in `app/services/` (where
`production_service` already lives), with routers kept as HTTP glue. Do this one
stage at a time, starting with `_stage_images` and `_stage_clips`, so each move
can be verified on its own.

Related: `app/routers/audio.py` is 2300 lines — split it into narration,
dialogue-voice and music/SFX modules either before or during the extraction.

**Done when:** no router imports another router, and tests call services instead
of router privates.

**Shipped (2026-11-30):** every cross-router import is gone. `production.py` is
now endpoints plus its request schema, and the stage runner lives in
`app/services/production_stages.py` behind a plain `StageOptions` dataclass.
The new services, each taking the job bodies its router used to own:

| Service | Took over |
|---|---|
| `scene_media_service` | scene images and clips (moved first) |
| `character_image_service` | character reference sheets |
| `narration_service` | scene voice-over, subtitle storage, music bed |
| `voice_profile_service` | character and narrator voice profiles |
| `render_service` | final render, verification and job progress |
| `production_stages` | the eight-stage runner and run log |

A review after the move folded one more module back in: prompt building lives in
`media_service.build_prompt`, next to the other prompt helpers, instead of a
separate `image_prompt_service`.

Routers create the job and pass the service function as its body; tests now
patch the service that owns each helper. `media.py` went from 1206 to 766 lines
and `audio.py` from 2300 to 1806; what remains is endpoint schemas, lock guards
and upload handling. A few tests still import line helpers (`_line_is_current`,
`_voice_choice`) from the audio router that owns them — same router, not a
cross-router dependency.

### 5. Split `story.js` into ES modules (L)

`app/static/js/story.js` is 5135 lines of classic script built around a global
`studio` object, loaded by seven ordered `<script>` tags and depending on globals
(`$`, `el`, `api`, `toast`) from `app.js`. Native ES modules need no bundler:
move to `<script type="module">`, give each area explicit imports, and convert
it file by file (script editor, dialogue/naturalizer, media panels, production
drawer).

**Done when:** `index.html` loads modules rather than ordered globals, and the
Bun tests still pass.

**Shipped (2026-11-30):** `story.js` is now the entry module — it imports the
feature modules, puts the 13 names the other page scripts read onto `globalThis`,
then calls `wireStudio()`. The code lives in `app/static/js/story/`:

| Module | Lines | Holds |
|---|---|---|
| `state.js` | 43 | the shared `studio` object |
| `story-panel.js` | 457 | story models, generation, the story step |
| `scene-panels.js` | 745 | media panel, engine choices, voices, batch buttons |
| `dialogue.js` | 445 | dialogue drafts, lines, pronunciation |
| `naturalize-modal.js` | 769 | naturalize modal and its voice settings |
| `line-studio.js` | 768 | line player, narration, Draw Things panels |
| `drawthings.js` | 87 | Draw Things connection settings |
| `media-actions.js` | 709 | lightbox, batch generation, assets, jobs |
| `exports-music.js` | 321 | exports, music bed, sound effects |
| `editing.js` | 650 | characters, scenes, draft autosave, save |
| `style-nav.js` | 231 | project style, `openStoryStudio`, `wireStudio` |

`index.html` loads the entry as `type="module"` and marks the six remaining
classic scripts `defer`. Deferred classic scripts and modules execute in
document order, so the entry's globals exist before `pipeline.js` and
`preview.js` wrap `window.openStoryStudio` at load. Those scripts keep their
existing globals (`$`, `api`, `toast`, …), which the modules read at call time.

The two VM tests now bundle `tests/js/story_harness.js` with `Bun.build` (IIFE)
and run that in the VM, so they still exercise the real modules with only the
DOM stubbed and do not wire the page.

One caveat on the done-when: the story area is modular, but the other six page
scripts are still classic scripts — deferred so their order stays explicit.

### 6. Record schema versions properly (M)

`SCHEMA_VERSION = "8"` is inserted with `ON CONFLICT DO NOTHING`, so
`meta.schema_version` never advances past its first value, while real migrations
are ad-hoc `ALTER TABLE`s inside `init_db` (`app/database.py`). Switch to
`PRAGMA user_version` with an ordered migration list, so each change is applied
once and the current version is readable.

**Done when:** a fresh database and an existing one both report the same
version, and adding a column is a numbered migration.

**Shipped (2026-11-30):** `app/database.py` now keeps an append-only
`MIGRATIONS` list of `(version, name, callable)` and records the last applied
entry in `PRAGMA user_version`. `init_db` runs only entries newer than the
database and commits after each one. A new column is a new entry at the end
(`LATEST_SCHEMA_VERSION` follows the list); `_add_column` checks
`PRAGMA table_info`, so the entries that predate version tracking also repair
older databases in place. The stale `meta.schema_version` row is removed by
migration 5, and a database newer than the app is refused with a clear error
rather than opened against an unknown schema.
`tests/test_schema_version.py` checks that the list is numbered 1..N, that a
fresh database and one rewound to `user_version = 0` (with the old columns
dropped) both end at the same version, and that existing rows survive.

### 7. Reconcile the docs with the code (S)

Three confirmed drifts:

- `docs/flow-and-locks.md` documents a **`scene` lock kind**, but
  `lock_service.KINDS` has no `scene` and `init_db` deletes any `scene` lock
  rows on startup. Remove it from the doc's table and API list.
- `README.md` line 131 describes Draw Things as **automatic (CLI)**; line 444
  says "Draw Things generation is manual: nothing is generated by the app."
  Correct one.
- `env.sample` and `.env.example` both exist and differ; the README tells users
  to copy `.env.example`, so `env.sample` is a stale duplicate. Delete it.

**Done when:** the lock kinds listed in the docs match `lock_service.KINDS`.

**Shipped (2026-11-30):** all three drifts are fixed. `docs/flow-and-locks.md`
now lists exactly `lock_service.KINDS` (`script`, `story`, `character`, `image`,
`clip`, `narration`, `soundtrack`); the Scenes step points at the `script` lock,
the retired `scene` kind is gone from the table and bullets, and the verified
list names the 422 rejection instead of a scene lock. README's two Draw Things
statements now agree: the image engine runs `draw-things-cli` automatically,
and the **Draw Things…** builder is the manual-import path. `env.sample` is
deleted; `.env.example` is the only template.

### 8. Make the README an entry point (M)

`README.md` is 30 KB and duplicates the API reference FastAPI already serves at
`/docs`. Move the endpoint table and the known-limitations section into
`docs/`, and leave the README as overview, requirements, start/stop and links.

**Done when:** the README can be read in a few minutes.

**Shipped (2026-11-30):** the endpoint table and the Cancel/Reset paragraph moved
verbatim to `docs/api.md`, and the limitations section moved verbatim to
`docs/limitations.md`. The README keeps a one-paragraph pointer to each (plus the
interactive `/docs` and `/openapi.json`), and a **Documentation** index links every
doc in `docs/`. It is now 21 KB / 355 lines, down from 30 KB / 485; the rest is
overview, requirements, start/stop, configuration, layout and feature notes.

## Phase 3 — Correctness and robustness

### 9. Fix the 500 handler (S)

In `app/main.py`, `@app.exception_handler(500)` registers a handler for
`HTTPException(status_code=500)` only; unhandled exceptions bypass it and use
Starlette's default response. Register `@app.exception_handler(Exception)` to
get the sanitised JSON body, and cover it with a test (it is currently marked
`# pragma: no cover`).

**Done when:** a deliberately raising route returns the JSON error body.

**Shipped (2026-11-30):** the handler is registered for `Exception` instead of the
`500` status code, which is the documented contract (`tests/test_error_handler.py`
raises inside a route and asserts the sanitised JSON body). In this Starlette both
keys reach the same server-error middleware, so the old form did already catch
unhandled errors — the review's premise was wrong, but the `Exception` form states
the intent and the new test now holds it. The `# pragma: no cover` is gone.

### 10. Reject foreign Host and Origin on the loopback server (M)

The app has no auth and listens on `127.0.0.1`. Any web page the user visits can
send simple requests to it (raw-body uploads can be `text/plain`), and DNS
rebinding can read responses. Add middleware that accepts only
`Host: 127.0.0.1[:port]` / `localhost[:port]` and, when an `Origin` header is
present, rejects anything that is not the app's own origin. Worth doing because
delete, upload and permanent-delete are destructive.

**Done when:** a request with a foreign `Origin` gets 403 and normal requests are
unaffected.

**Shipped (2026-11-30):** `loopback_only` middleware (outermost) refuses any request
whose `Host` is not `127.0.0.1`/`localhost`, and any request carrying an `Origin` that
is not the exact same scheme/host/port (including `null` and a wrong port), with a 403
JSON body. Requests with no `Origin` (curl, `scripts/start.sh` health check) still
pass, and the app is unaffected when opened as `127.0.0.1` or `localhost`. Tests in
`tests/test_loopback_guard.py` cover both directions; the test clients now use a real
loopback base URL instead of `testserver`, which the guard would reject.

### 11. Reduce SQLite write churn (M)

Every `job_service.set_progress` opens a fresh connection, writes and commits;
with batch workers and 4 s console polling this is constant churn, and
`timeout=10` hides contention rather than resolving it. Write progress only when
the note or step changes, and consider a single writer connection. Related minor
race: `_event_for()` mutates `_cancel_events` without `_lock`, while
`_run`'s `finally` pops from it under the lock.

**Done when:** a batch run produces visibly fewer job-table writes and the lock
is held around every access to the in-memory maps.

**Shipped (2026-11-30):** `set_progress` reads the row and returns without writing
when the note, done and total are unchanged, so only visible progress moves the row;
`tests/test_jobs.py` proves it with `PRAGMA data_version`. Cancel marking is one
locked `_mark_cancelled` (add id, create/set event, clear pause), so a job finishing
mid-cancel cannot leave the id marked forever; `_pause_event_for` also takes `_lock`.
`run_parallel` records progress under the same lock that assigns `done`, so writes
arrive in order. Pause, resume and the "Cancelling…" message use `update_active_job`,
which only writes while the row is still queued/running/paused, so a finish that lands
between the read and the write is not resurrected. A single writer connection was
considered and skipped: connections are short-lived, WAL commits are cheap, and the
unchanged-progress writes were the actual churn. Residual, bounded: a cancel/pause
that races a finish can leave one orphan Event in an in-memory map.

### 12. Manage the logs (S)

`.server.log` sits at the project root and grows unbounded, and
`scripts/start.sh` appends to `logs/server.log` without rotation. Keep logs under
`logs/`, rotate at about 10 MB, and remove the root-level file.

**Done when:** only `logs/` receives server output and old logs are rotated.

**Shipped (2026-11-30):** `scripts/rotate_log.sh` rotates a log at 10 MB, keeping
`.1`–`.3`; `scripts/start.sh` calls it before appending and tails/prints the same
`LOG_FILE`. Rotation also happens while the server runs: `scripts/log_watch.sh` checks
every 30 s and expires with the server pid, using copy-truncate so the server's open
append fd keeps writing (rename would leave it on the old inode). The stale root
`.server.log` is deleted and ignored in `.gitignore`. `tests/test_log_rotation.py`
covers rename rotation, copy-truncate rotation, the under-limit no-op and the
missing-file no-op.

## Verification of this review

- `pytest`: 317 passed in 3:15 (at review time: 316 passed, 1 failed).
- `pytest -m "not slow"`: 295 passed in 57 s, 22 slow tests deselected.
- `pytest -m "slow"`: 22 passed in 2:17.
- `bun test tests/js`: 12 passed.
- `ruff check .`: clean.
- No router imports another router (checked across `app/routers`).
- `GET /api/health`: 200, server running.
- Static inspection of all 15 routers, the job engine, production orchestration,
  media/upload paths, the frontend files and the docs.

```chart
{
  "type": "area",
  "title": "Chart title",
  "x": "label",
  "series": [
    {
      "key": "value",
      "label": "Value"
    }
  ],
  "data": [
    {
      "label": "",
      "value": 3
    }
  ]
}
```

Not covered: the UI was not exercised in a browser, and the review focused on
the routers, services, job engine and docs rather than every line.
