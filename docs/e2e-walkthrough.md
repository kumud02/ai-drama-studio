# End-to-end walkthrough

A step-by-step check that takes one project from an empty folder to a verified
MP4 on this machine. Everything is local: `127.0.0.1:8000`, SQLite in `data/`,
media under each project folder, FFmpeg for assembly.

There are two tracks. **Track A** is the click-through a person does in the
browser; **Track B** is the same pipeline driven by `curl`, useful for a quick
smoke test or to confirm the API without touching the UI. Do A once by hand,
then B whenever you change the backend.

Mock providers are used throughout, so the walkthrough runs in minutes and
needs no model weights or API keys. Where a real engine changes the expectation
(Draw Things, LTX-Video, VoiceStudio) the step says so.

---

## 0. What "done" means for this walkthrough

- A project exists with a story of 2+ scenes.
- Every scene has an approved image and an approved clip.
- The script is locked, character sheets and scene media are approved.
- `GET /validate` reports `render_ok: true` and no blocking errors.
- A render finishes and `GET /exports` shows a `verification.ok: true` entry.
- `ffprobe` on the exported file shows H.264 video, AAC audio, `mov_text`
  subtitles and a duration close to the sum of the clips.
- A second full production run reuses everything (no new media ids).
- Editing one scene's action or camera marks only that scene stale.
- A locked asset cannot be replaced or deleted.

---

## 1. Before you start

Run from the project folder:

```bash
cd /path/to/ai-drama-studio        # the folder with app/, scripts/, requirements.txt
```

Check the three required pieces:

```bash
python3.13 --version                # 3.13.x
ffmpeg -version | head -1           # any recent build
ffprobe -version | head -1
```

If `.venv` does not exist yet:

```bash
python3.13 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
```

Optional engines are detected at runtime; nothing needs to be running for the
mock path:

| Engine | Needed for | Check |
|---|---|---|
| Ollama | real story text | `curl -s 127.0.0.1:11434/api/tags` |
| Draw Things CLI | automatic images | `which draw-things-cli` |
| ComfyUI | images | `curl -s 127.0.0.1:8188/system_stats` |
| LTX-Video | automatic clips | provider list in the Images step |
| VoiceStudio | speech audio | starts on the first voice line |
| Wav2Lip | lip-sync | otherwise lip-sync is a manual hand-off |

Do not delete `data/` to "start clean" unless you mean it: that folder holds
every project, asset and export.

---

## 2. Start the server and open the app

```bash
./scripts/start.sh
```

Expected:

```
AI Drama Studio is running: http://127.0.0.1:8000
Logs: …/logs/server.log   Stop with: ./scripts/stop.sh
```

Confirm the API answers:

```bash
curl -fsS http://127.0.0.1:8000/api/health
# {"status":"ok", ...}
```

Open <http://127.0.0.1:8000> in the browser. The dashboard shows service status
and the project list. If the port is busy, set `ADS_PORT` in `.env` and restart.

Watch the log while you work in another terminal:

```bash
tail -f logs/server.log
```

---

## 3. Track A — the browser walkthrough

The flow bar has six steps: **Story → Script → Characters → Images & clips →
Sound & subtitles → Render**. You can jump freely; locks and the Full production
panel are what gate generation.

### Step 1 — Create the project

1. Dashboard → **New project**.
2. Fill in: title, one-line idea, language (`English` or `Nepali`), aspect ratio
   (`9:16` for Shorts/Reels/TikTok), target duration (e.g. 30 s), style (e.g.
   `cinematic 3D render`).
3. Create.

**Expect:** the project opens on the **Story** step with the engine strip showing
what this machine can run. No story exists yet; later steps are marked blocked.

### Step 2 — Generate the story

1. In **Story brief**, keep or edit the idea.
2. Choose the **Mock** story provider (or Ollama if it is running).
3. Set scene count to `2` for a fast run.
4. **Generate story**; watch the job bar.

**Expect:** two scenes with ids like `scene-1`, `scene-2`, each with location,
time, action, narration and dialogue where the sample story has it. The flow
moves to **Script**. The run creates a story version you can inspect under
Versions.

### Step 3 — Review and lock the script

1. On **Script**, open a scene and edit the text: action, dialogue, and the
   direction fields:
   - **Shot** — e.g. `medium close-up`
   - **Camera** — e.g. `slow handheld push-in`
   - **Lighting** — e.g. `warm lamp key, cool blue rim`
   - **Continuity** — e.g. `the cracked brass lamp stays in her left hand`
   - **Speaks on screen (lip-sync)** — `Auto`, `Yes — face on camera` or
     `No — voice-over only`
2. **Save** the script.
3. Press **🔓 Lock script** in the Script panel.

**Expect:** the lock turns to 🔒, the Characters and Images steps unblock, and
scene fields become read-only. Editing and saving the script is what keeps the
work honest; generation below reads this document.

### Step 4 — Cast the characters

1. Open **Characters**. Each character from the story is listed with profile
   fields (age, appearance, clothing, voice notes, and the optional identity
   fields: identity notes, palette, signature props).
2. **Generate reference** for each character with the **Mock** image provider
   (or Draw Things / ComfyUI).
3. Approve each sheet.

**Expect:** `2/2 with a reference image` in the step stats. Approving a new
version of a sheet stales only the scenes that character appears in; older
versions stay listed.

### Step 5 — Images and clips

For each scene, on the same card:

1. **Generate image** (Mock is instant; Draw Things takes ~1–2 min per image).
2. Check the prompt includes the scene action, cast, direction and continuity.
3. **Approve** the image.
4. **Generate clip** from the approved image (Mock; LTX-Video for real motion).
5. **Approve** the clip.

**Expect:** the step stats read `2/2 images · 2/2 clips`. A clip needs an
approved image first; the button is disabled and the API returns `409`
otherwise. If the scene has on-screen dialogue, the scene shows the lip-sync
action — manual when Wav2Lip is not installed.

> Faster path: the **Full production** panel at the top of any step does all of
> this in dependency order. Leave **Auto-approve** checked, press **Start
> production**, and watch the run log. It is the same orchestration used by
> Track B.

### Step 6 — Sound and subtitles

1. **Sound & subtitles**: generate narration or dialogue voice per scene with
   the mock (silent but correctly timed) or VoiceStudio.
2. Generate **subtitles** for each scene.
3. Optionally generate a **music bed** from a mood; one is synthesized at render
   time if you skip it.

**Expect:** `2 voiced · 2 subtitles` and a music bed or "no music bed". The bed
ducks under speech automatically.

### Step 7 — Validate before rendering

Open **Render** and press **Check** (or call `GET /validate`).

**Expect:**

- `render_ok: true` when every scene has an approved clip and FFmpeg works.
- **Errors** only for: no story/scenes, missing or unreadable clips, unreadable
  duration, no FFmpeg, unwritable output folder, bad aspect ratio.
- **Warnings** (never blocking): unapproved references, stale images, missing
  voice, missing lip-sync, missing subtitles, no music, missing camera/shot on
  on-screen dialogue scenes.

If a warning matters to you, fix it. If it does not, leave it — the render gate
only refuses on errors, and `allow_partial` never bypasses a missing clip.

### Step 8 — Render the film

1. **Render** with a transition choice (`cut` by default).
2. Wait for the job.

**Expect:** an export appears in the list with a player and a download link,
duration ≈ 2 × clip length, plus a verification block. A failed verification
still writes the file but says why (`verification.issues`).

### Step 9 — Inspect the file on disk

```bash
ls -lh data/projects/*/exports/
ffprobe -v error -show_entries stream=codec_name,width,height \
  -show_entries format=duration -of json data/projects/<dir>/exports/<file>.mp4
```

**Expect:** `h264` video at the project's resolution, `aac` audio, `mov_text`
subtitle stream, duration within ~1.5 s of the requested total.

### Step 10 — Make the pipeline prove itself

1. Edit one scene's **Camera** (unlock the script first), save.
2. Re-open **Full production**: the checklist shows that scene's image and clip
   as `stale`; the other scene stays `approved`.
3. Press **Start production**. Only the stale scene's media is regenerated; the
   run log says `reuse` for everything else.
4. Press **Cancel** during a long run once, then **Resume** — it continues from
   the stage it reached, not from the start.
5. Lock a scene's image, then try **Regenerate** — the app refuses, and
   production skips that asset with a log line.

**Expect:** exactly the changed scene is redone, locks are respected, and resume
picks up the cursor.

---

## 4. Track B — headless smoke test with curl

All commands assume `BASE=http://127.0.0.1:8000`. Copy the helper block once per
shell.

```bash
BASE=http://127.0.0.1:8000

json() { python3 -c 'import json,sys; d=json.load(sys.stdin); print(eval(sys.argv[1]))' "$1"; }

wait_job() {
  local id="$1" status
  for _ in $(seq 1 600); do
    status=$(curl -fsS "$BASE/api/jobs/$id" | json 'd["status"]')
    case "$status" in
      completed|failed|cancelled) curl -fsS "$BASE/api/jobs/$id"; return 0 ;;
    esac
    sleep 0.5
  done
  echo "job $id did not finish" >&2; return 1
}
```

### 4.1 Create a project and generate a mock story

```bash
PROJECT=$(curl -fsS -X POST "$BASE/api/projects" \
  -H 'content-type: application/json' -d '{
    "title": "E2E Smoke",
    "idea": "A girl and a potter rebuild a broken lamp.",
    "language": "en",
    "aspect_ratio": "9:16",
    "target_duration_sec": 12,
    "style": "cinematic 3D render",
    "audience": ""
  }' | json 'd["id"]')
echo "$PROJECT"

JOB=$(curl -fsS -X POST "$BASE/api/projects/$PROJECT/story/generate" \
  -H 'content-type: application/json' \
  -d '{"provider":"mock","model":"mock","scene_count":2}' | json 'd["job_id"]')
wait_job "$JOB" | json 'd["status"]'          # completed
```

**Check:** the story document has two scenes.

```bash
curl -fsS "$BASE/api/projects/$PROJECT/story" | json '[s["id"] for s in d["document"]["scenes"]]'
```

### 4.2 Add direction and lock the script

Save the document back with direction on scene 1 (the JSON must be the whole
`document`, not a partial patch):

```bash
DOC=$(curl -fsS "$BASE/api/projects/$PROJECT/story" | json 'd["document"]')
DOC=$(python3 - "$DOC" <<'PY'
import json, sys
doc = json.loads(sys.argv[1])
scene = doc["scenes"][0]
scene["camera"] = "slow handheld push-in"
scene["shot"] = "medium close-up"
scene["lighting"] = "warm lamp key"
scene["continuity"] = "brass lamp in her left hand"
print(json.dumps(doc))
PY
)
curl -fsS -X PUT "$BASE/api/projects/$PROJECT/story" \
  -H 'content-type: application/json' -d "{\"document\": $DOC}" >/dev/null

curl -fsS -X PUT "$BASE/api/projects/$PROJECT/locks" \
  -H 'content-type: application/json' \
  -d '{"kind":"script","target_id":"","locked":true}'
```

**Check:** flow step `script` is `done` and `characters`/`images` are no longer
blocked:

```bash
curl -fsS "$BASE/api/projects/$PROJECT/flow" | json \
  '[(s["id"], s["done"], s["blocked"]) for s in d["steps"]]'
```

### 4.3 One full production run (all mock)

This generates references, images, clips, voice, subtitles, music, validates and
renders in one job.

```bash
JOB=$(curl -fsS -X POST "$BASE/api/projects/$PROJECT/production" \
  -H 'content-type: application/json' \
  -d '{"image_provider":"mock","video_provider":"mock","auto_approve":true}' \
  | json 'd["job_id"]')
wait_job "$JOB" | json 'd["status"]'          # completed
```

**Check the run record, checklist and log:**

```bash
curl -fsS "$BASE/api/projects/$PROJECT/production" | python3 -m json.tool | less
```

Look for:

- `run.status == "completed"`, `run.stage == "export"`.
- `checklist[*].image.status == "approved"`, same for `clip`, `voice`.
- `run.log` contains each stage in order and `export` last.
- `validation.render_ok == true`.

### 4.4 Validate and render by hand (the gate the UI uses)

```bash
curl -fsS "$BASE/api/projects/$PROJECT/validate" | json 'd["render_ok"]'   # True

JOB=$(curl -fsS -X POST "$BASE/api/projects/$PROJECT/render" \
  -H 'content-type: application/json' -d '{"transition":"cut"}' | json 'd["job_id"]')
wait_job "$JOB" | json 'd["status"]'          # completed

curl -fsS "$BASE/api/projects/$PROJECT/exports" | python3 -m json.tool | less
```

**Check:** the newest export has `settings.verification.ok == true`, a
duration in the same block, and `settings.partial == false`.

### 4.5 Prove reuse and invalidation

Run production again: no new assets should be created.

```bash
BEFORE=$(curl -fsS "$BASE/api/projects/$PROJECT/media" | json 'len(d["assets"])')
JOB=$(curl -fsS -X POST "$BASE/api/projects/$PROJECT/production" \
  -H 'content-type: application/json' \
  -d '{"image_provider":"mock","video_provider":"mock","auto_approve":true}' \
  | json 'd["job_id"]')
wait_job "$JOB" >/dev/null
AFTER=$(curl -fsS "$BASE/api/projects/$PROJECT/media" | json 'len(d["assets"])')
echo "$BEFORE -> $AFTER"                      # identical numbers
```

Now change one scene's camera and run only the images + clips stages:

```bash
DOC=$(curl -fsS "$BASE/api/projects/$PROJECT/story" | json 'd["document"]')
DOC=$(python3 - "$DOC" <<'PY'
import json, sys
doc = json.loads(sys.argv[1])
doc["scenes"][0]["camera"] = "crane rise"
print(json.dumps(doc))
PY
)
curl -fsS -X PUT "$BASE/api/projects/$PROJECT/story" \
  -H 'content-type: application/json' -d "{\"document\": $DOC}" >/dev/null

curl -fsS "$BASE/api/projects/$PROJECT/validate" | json \
  '[(c["code"], c.get("scene_id"), c["blocks_render"]) for c in d["checks"] if c["code"].startswith("stale")]'
```

**Check:** the first scene's image and clip are `stale`; the second scene is
untouched. Then resume production for just those stages:

```bash
JOB=$(curl -fsS -X POST "$BASE/api/projects/$PROJECT/production" \
  -H 'content-type: application/json' \
  -d '{"resume":true,"auto_approve":true,"stages":["images","clips"]}' \
  | json 'd["job_id"]')
wait_job "$JOB" >/dev/null
curl -fsS "$BASE/api/projects/$PROJECT/production" | json \
  '[(r["order"], r["image"]["status"], r["clip"]["status"]) for r in d["checklist"]]'
```

**Expect:** both scenes back to `approved`, and the other scene's asset ids
unchanged from before the edit.

### 4.6 Failure paths worth seeing once

| Scenario | How | Expected |
|---|---|---|
| Render with a clip missing | delete one approved clip asset, then `POST /render` | `409` naming the blocking error; no export written |
| Partial render opt-in | same, `POST /render {"allow_partial": true}` | still `409`: missing clips are never bypassed |
| Locked asset | lock `image`/`scene-1`, try regenerating it | `409`; production logs a skip, other work continues |
| Concurrent run | start production twice quickly | second call `409`; first run id is returned by `GET /production` |
| Cancel | start a real (Draw Things/LTX) run, `POST /production/{run_id}/cancel` | run `cancelled`, finished assets kept; `resume:true` continues |

---

## 5. Definition of done

Tick each one before calling the build healthy:

- [ ] `./scripts/start.sh` reports running and `/api/health` returns ok.
- [ ] Story generates with the mock and produces the requested scene count.
- [ ] Script saves, locks, and blocks character/image generation before the lock.
- [ ] Every character has an approved reference sheet.
- [ ] Every scene has an approved image and clip; scene direction is visible in
      the stored image prompt and clip prompt.
- [ ] Voice and subtitles exist for every spoken scene.
- [ ] `/validate` returns `render_ok: true`; warnings are understood.
- [ ] Export exists with `verification.ok: true`; `ffprobe` shows H.264 + AAC +
      subtitles at the expected size/duration.
- [ ] A second production run creates no new assets.
- [ ] Changing one scene's action/camera stales exactly that scene's image/clip.
- [ ] Locks prevent replacement, and resume/cancel behave as above.

---

## 6. Troubleshooting

| Symptom | Likely cause | Fix |
|---|---|---|
| `./scripts/start.sh` says not running | stale `.server.pid` or port in use | `./scripts/stop.sh`, check `lsof -nP -iTCP:8000 -sTCP:LISTEN`, restart |
| UI loads but API calls 404 | older build still running | stop and start so the new code and routes load |
| Story generation fails | no Ollama and mock not selected | choose the mock provider, or start Ollama |
| Characters/Images are blocked | the script is not locked yet | lock the Script step |
| Image provider not in the list | CLI/ComfyUI not installed or not reachable | use mock, or install/start the engine; check `/capabilities` |
| Clip `409` | no approved image for that scene | approve the image first |
| Render `409` | validation errors (missing/unreadable clip, FFmpeg) | read `errors` in `/validate`; fix clips or FFmpeg |
| Export exists but verification failed | missing audio stream, unreadable duration, wrong size | read `settings.verification.issues`; usually a clip or FFmpeg problem |
| Audio missing in export | no approved voice/music; silent mock voice | expected with mock voice; generate a music bed or real voice |
| Job stuck in `queued` | one heavy job at a time; another is running | `GET /api/jobs/active`, wait or cancel that job |
| Production `409` | a run is already active | `GET /production` for its id, wait or cancel |
| Checklist shows `review` | media generated but not approved | approve it, or rerun production with auto-approve |

Logs: `logs/server.log`. Jobs: `GET /api/jobs`, `GET /api/jobs/active`. Run
history: `GET /api/projects/{id}/production` (`runs`).

---

## 7. Cleanup

Stop the server when you are done:

```bash
./scripts/stop.sh
```

To remove the smoke-test project, archive it from the dashboard (it moves to
Trash) or delete it permanently there. Deleting a project removes its folder and
assets; exports are not kept elsewhere. Leave `data/` alone if you want to keep
the real projects.
