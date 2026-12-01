# API

The app serves this reference interactively at `http://127.0.0.1:8000/docs`
(OpenAPI JSON at `/openapi.json`). The list below is the same surface, grouped by
area, with the request shape and the status code where they are not obvious.

```
GET    /api/health                         service + provider status
GET    /api/providers                      ollama/ffmpeg + image/video/tts engines
GET    /api/models/ollama                  installed models with capabilities
POST   /api/models/ollama/test             one-word round trip
GET    /api/projects/{id}/flow             step state, next action, locks
GET    /api/projects/{id}/capabilities     text/image/video/voice/lipsync/render engines
GET    /api/projects/{id}/locks            locked assets
PUT    /api/projects/{id}/locks            {kind, target_id, locked}
GET    /api/projects/{id}/lipsync/providers
POST   /api/projects/{id}/lipsync/jobs     {scene_id, provider} → needs_manual_import
POST   /api/projects/{id}/lipsync/import   ?scene_id=&filename= lip-synced MP4
GET    /api/story/providers                ollama / openai / gemini / mock, key presence, pricing
POST   /api/story/providers/test           {provider, model} cheap key/connectivity check

GET    /api/projects                       ?include_archived=true
POST   /api/projects
GET    /api/projects/{id}
PATCH  /api/projects/{id}
DELETE /api/projects/{id}                  moves row + folder to Trash
POST   /api/projects/{id}/duplicate        {title?} → copy of story, media, voices, notes
GET    /api/projects/{id}/backup           one ZIP: manifest.json + files/…
POST   /api/projects/import                raw ZIP body → new project (never overwrites)
GET    /api/storage                        bytes per project, Trash size, free disk space

GET    /api/projects/{id}/story            latest version + document
PUT    /api/projects/{id}/story            save editor contents as a new version
GET    /api/projects/{id}/story/versions
DELETE /api/projects/{id}/story            delete the story + everything generated from it
POST   /api/projects/{id}/story/generate   → 202 {job_id} · {provider, model, temperature, scene_count}
POST   /api/projects/{id}/story/rewrite    → 202 {job_id, scene_ids} · {provider, model, instruction}
                                           rewrites only unlocked scenes; locked scenes are kept byte for byte

GET    /api/projects/{id}/media            ?scene_id=&asset_type=
POST   /api/projects/{id}/scenes/{scene}/image    → 202 {job_id}
POST   /api/projects/{id}/scenes/{scene}/video    → 202 {job_id}
POST   /api/projects/{id}/scenes/{scene}/voice    → 202 {job_id}
POST   /api/projects/{id}/scenes/{scene}/voice/upload?filename=take.wav
GET    /api/projects/{id}/scenes/{scene}/subtitles
POST   /api/projects/{id}/scenes/{scene}/subtitles     (generate)
PUT    /api/projects/{id}/scenes/{scene}/subtitles     {text}
GET    /api/projects/{id}/subtitles.srt                whole-story SRT
GET    /api/projects/{id}/music                        tracks + the approved bed
POST   /api/projects/{id}/music                        → 202 {job_id} {provider, style}
POST   /api/projects/{id}/music/upload?filename=bed.wav
GET    /api/projects/{id}/scenes/{scene}/sfx
POST   /api/projects/{id}/scenes/{scene}/sfx           → 202 {job_id} {provider, kind}
POST   /api/projects/{id}/scenes/{scene}/sfx/upload?filename=hit.wav
POST   /api/projects/{id}/media/{asset}/approve|reject
DELETE /api/projects/{id}/media/{asset}
POST   /api/projects/{id}/characters/{character}/reference?filename=face.png
GET    /media/{project_id}/{path}          project files, traversal-guarded

GET    /api/projects/{id}/image/providers  Draw Things detection, target stages, defaults
GET    /api/projects/{id}/image/models     model files on disk (read-only)
GET    /api/projects/{id}/image/prompt     ?target=&scene_id=&character_id= built prompt
POST   /api/projects/{id}/image/jobs       → 202 {job_id} status needs_manual_import
GET    /api/projects/{id}/image/jobs       recent jobs (newest first)
GET    /api/projects/{id}/image/jobs/{job_id}
POST   /api/projects/{id}/image/import     ?target=&scene_id=&character_id=&filename=[&job_id=]

POST   /api/projects/{id}/render           → 202 {job_id}
GET    /api/projects/{id}/exports
GET    /api/projects/{id}/scenes/{scene}/preview
POST   /api/projects/{id}/scenes/{scene}/preview  202 {job_id} · 200 {reused, asset_id}
                                           {voice: dialogue|narration|none, sfx, music}
PATCH  /api/projects/{id}/scenes/{scene}/lines/{index}  {offset, trim_start, trim_end}
GET    /api/jobs/{job_id}
GET    /api/jobs/active                    jobs still queued or running
POST   /api/jobs/{job_id}/cancel           ask the engine to stop (any step)
POST   /api/jobs/{job_id}/reset            stop waiting now, even if the engine is wedged
```

Every long step (story, image, clip, narration, music, sound effect, export) runs as a
job, and the job bar shows **Cancel** and **Reset** while it is active — on any step,
not just story. **Cancel** asks the engine to stop: the worker checks between steps,
FFmpeg/`say` processes are terminated, the LTX worker is stopped, ComfyUI is
interrupted, and an Ollama stream is abandoned immediately (the request lives on its
own thread, so a runner wedged before its first token cannot hold the app hostage).
**Reset** stops waiting at once, frees the heavy-job slot so the next job can start, and
discards any late result. After a page reload the bar re-attaches to a job that is still
queued or running.

## Models and performance

```
GET    /api/models/hardware                 chip, RAM, storage, macOS, Metal, RAM profile
GET    /api/models/registry                 every model with status, compatibility, estimate, tasks
GET    /api/models/recommended?task=…       best compatible model, alternates, video presets
GET    /api/models/benchmarks               recent local benchmark rows
GET    /api/models/estimate?model_id=&kind= median local runtime, or null (Unknown)
GET    /api/models/storage-plan?model_id=  download + staging + reclaim and blockers
POST   /api/models/switch                   plan only; never deletes or installs before download
POST   /api/models/{id}/install             409 unless the model is already installed
GET    /api/models/{id}                     one evaluated model
```
