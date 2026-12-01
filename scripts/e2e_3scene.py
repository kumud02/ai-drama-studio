#!/usr/bin/env python3
"""One real end-to-end run: a 3-scene story through every engine this Mac has.

Drives the running app over its own HTTP API and uses no mock provider at any
step:

    Gemini story -> Draw Things character sheets and scene stills
    -> LTX-Video clips -> VoiceStudio dialogue (OmniVoice)
    -> subtitles -> FFmpeg MP4 with a music bed

Run it against a started server:

    .venv/bin/python scripts/e2e_3scene.py

Environment:
    ADS_E2E_BASE_URL   default http://127.0.0.1:8000
    ADS_E2E_DATA_DIR   default ./data (where project folders live)
    ADS_E2E_KEEP=1     keep a failed project in the studio (default: trash it)
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path

import httpx

BASE = os.environ.get("ADS_E2E_BASE_URL", "http://127.0.0.1:8000").rstrip("/")
DATA_DIR = Path(os.environ.get("ADS_E2E_DATA_DIR", "data")).resolve()
REPORT_PATH = Path("logs") / "e2e-3scene-last.json"
KEEP_FAILED = os.environ.get("ADS_E2E_KEEP") == "1"

STORY_PROVIDER = "gemini"
STORY_MODEL = "gemini-2.5-flash"
IMAGE_PROVIDER = "draw-things"
VIDEO_PROVIDER = "ltx-video"
TTS_PROVIDER = "voicestudio"
MUSIC_PROVIDER = "pad-synth"
SCENE_COUNT = 3
TARGET_SECONDS = 15  # ~5 s per scene, the LTX 2B model's native length

client = httpx.Client(base_url=BASE, timeout=120.0)
started_at = time.monotonic()
report: dict = {"base_url": BASE, "started_at": datetime.now(timezone.utc).isoformat(), "steps": []}
run: dict = {"project_id": None}


def log(message: str) -> None:
    elapsed = time.monotonic() - started_at
    print(f"[{elapsed:7.1f}s] {message}", flush=True)


def api(method: str, path: str, **kwargs):
    response = client.request(method, path, **kwargs)
    if response.status_code >= 400:
        raise RuntimeError(f"{method} {path} -> HTTP {response.status_code}: {response.text[:800]}")
    if response.headers.get("content-type", "").startswith("application/json"):
        return response.json()
    return response.text


def step(name: str, seconds: float, **extra) -> None:
    entry = {"step": name, "seconds": round(seconds, 1), **extra}
    report["steps"].append(entry)
    detail = " ".join(f"{key}={value}" for key, value in extra.items())
    log(f"OK  {name} ({seconds:.1f}s) {detail}".rstrip())


def wait_job(job_id: str, label: str, timeout: float) -> dict:
    deadline = time.monotonic() + timeout
    last_note = 0.0
    while time.monotonic() < deadline:
        job = api("GET", f"/api/jobs/{job_id}")
        status = job["status"]
        if status == "completed":
            return job
        if status in ("failed", "cancelled"):
            raise RuntimeError(
                f"{label} {status}: {job.get('error') or job.get('message') or 'no detail'}"
            )
        now = time.monotonic()
        if now - last_note >= 20:
            last_note = now
            log(f"... {label}: {status} — {job.get('message') or ''}")
        time.sleep(2)
    raise RuntimeError(f"{label} did not finish within {int(timeout)}s (job {job_id})")


def assets(project_id: str, asset_type: str, scene_id: str | None = None) -> list[dict]:
    params = {"asset_type": asset_type}
    if scene_id:
        params["scene_id"] = scene_id
    return api("GET", f"/api/projects/{project_id}/media", params=params)["assets"]


def generate(project_id: str, path: str, asset_type: str, *, scene_id: str | None, timeout: float, **payload):
    before = {asset["id"] for asset in assets(project_id, asset_type, scene_id)}
    job = api("POST", path, json=payload)
    started = time.monotonic()
    finished = wait_job(job["job_id"], f"{asset_type}", timeout)
    created = [
        asset
        for asset in assets(project_id, asset_type, scene_id)
        if asset["id"] not in before
    ]
    if not created:
        raise RuntimeError(f"{asset_type}: job finished but registered no new asset")
    asset = created[0]
    provider = (finished.get("result") or {}).get("provider") or asset.get("provider")
    if provider in (None, "", "mock"):
        raise RuntimeError(f"{asset_type} used provider {provider!r}; this run must be real")
    return asset, provider, round(time.monotonic() - started, 1)


def require(name: str, condition: bool, detail: str = "") -> None:
    if not condition:
        raise RuntimeError(f"Check failed: {name} {detail}".strip())


def audio_stats(path: Path) -> dict:
    """Duration, loudness and stream presence for any audio or video file."""
    probe = subprocess.run(
        [
            "ffprobe", "-v", "error",
            "-show_entries", "stream=codec_type,duration:format=duration",
            "-of", "json", str(path),
        ],
        capture_output=True, text=True, check=True,
    )
    info = json.loads(probe.stdout or "{}")
    streams = info.get("streams", [])
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
    levels = subprocess.run(
        [
            shutil.which("ffmpeg"), "-hide_banner", "-nostdin",
            "-i", str(path), "-af", "volumedetect", "-f", "null", "-",
        ],
        capture_output=True, text=True, check=False,
    )
    mean_db = max_db = None
    for line in (levels.stderr or "").splitlines():
        if "mean_volume:" in line:
            mean_db = float(line.split("mean_volume:")[1].split("dB")[0].strip())
        elif "max_volume:" in line:
            max_db = float(line.split("max_volume:")[1].split("dB")[0].strip())
    duration = (audio or {}).get("duration") or info.get("format", {}).get("duration")
    return {
        "has_audio": audio is not None,
        "duration": round(float(duration), 3) if duration else None,
        "mean_db": mean_db,
        "max_db": max_db,
    }


def spoken_language(text: str) -> str:
    return "ne" if re.search(r"[\u0900-\u097F]", text or "") else "en"


def main() -> int:
    health = api("GET", "/api/health")
    data_dir = Path(health.get("data_dir") or DATA_DIR)
    log(f"app: {health.get('status')} · data: {data_dir}")

    # Providers must be the real ones; otherwise stop before spending minutes.
    story_providers = {p["id"]: p for p in api("GET", "/api/story/providers")["providers"]}
    require("gemini configured", story_providers.get(STORY_PROVIDER, {}).get("available", False),
            json.dumps(story_providers.get(STORY_PROVIDER, {}).get("detail", "")))

    project = api(
        "POST",
        "/api/projects",
        json={
            "title": "E2E · The Lost Child of Ason",
            "idea": (
                "A street-food vendor in Kathmandu is closing his stall at midnight when he "
                "finds a small girl who has lost her way. He walks her through the empty old "
                "city to her grandmother's door, and she leaves him a paper crane."
            ),
            "language": "en",
            "aspect_ratio": "9:16",
            "target_duration_sec": TARGET_SECONDS,
            "style": "cinematic realistic drama",
            "audience": "adults who like quiet, warm stories",
        },
    )
    project_id = project["id"]
    run["project_id"] = project_id
    log(f"project {project_id} · {project['dir_name']}")

    media_info = api("GET", f"/api/projects/{project_id}/media")
    image_providers = {p["id"]: p for p in media_info["image_providers"]}
    require(f"{IMAGE_PROVIDER} available",
            image_providers.get(IMAGE_PROVIDER, {}).get("available", False),
            str(image_providers.get(IMAGE_PROVIDER, {})))
    video_providers = {p["id"]: p for p in media_info["video_providers"]}
    require("ltx available", video_providers.get(VIDEO_PROVIDER, {}).get("available", False),
            str(video_providers.get(VIDEO_PROVIDER, {})))
    audio_info = api("GET", f"/api/projects/{project_id}/audio/providers")
    tts = {p["id"]: p for p in audio_info["tts_providers"]}
    require("VoiceStudio available", tts.get(TTS_PROVIDER, {}).get("available", False),
            str(tts.get(TTS_PROVIDER, {})))
    music_providers = {p["id"]: p for p in audio_info["music_providers"]}
    require("music engine available", music_providers.get(MUSIC_PROVIDER, {}).get("available", False),
            str(music_providers))
    require("ffprobe available", bool(shutil.which("ffprobe")), "ffprobe is needed to verify the MP4")

    # 1. Story ---------------------------------------------------------------
    t0 = time.monotonic()
    job = api(
        "POST",
        f"/api/projects/{project_id}/story/generate",
        json={
            "provider": STORY_PROVIDER,
            "model": STORY_MODEL,
            "temperature": 0.8,
            "scene_count": SCENE_COUNT,
            "note": "e2e real-engine run",
        },
    )
    finished = wait_job(job["job_id"], "story", 420)
    result = finished.get("result") or {}
    require("story provider", result.get("provider") == STORY_PROVIDER, str(result))
    document = api("GET", f"/api/projects/{project_id}/story")["document"]
    scenes = document["scenes"]
    characters = document["characters"]
    require("exactly 3 scenes", len(scenes) == SCENE_COUNT, f"got {len(scenes)}")
    step("story", time.monotonic() - t0, provider=result.get("provider"), model=result.get("model"),
         scenes=len(scenes), characters=len(characters))
    for scene in scenes:
        log(f"    {scene['id']}: {scene['title']} — {scene.get('action', '')[:80]}")

    # The sound step needs speech in every scene, so a scene the model wrote as
    # a silent beat is rewritten (for real, by Gemini) before any media exists —
    # the visual prompt must not drift after images are drawn.
    silent = [
        scene["id"]
        for scene in scenes
        if not (scene.get("dialogue") or (scene.get("narration") or "").strip())
    ]
    if silent:
        t0 = time.monotonic()
        log(f"    silent scenes {silent}: rewriting with {STORY_PROVIDER} to add one spoken line")
        job = api(
            "POST",
            f"/api/projects/{project_id}/story/rewrite",
            json={
                "provider": STORY_PROVIDER,
                "model": STORY_MODEL,
                "temperature": 0.6,
                "scene_ids": silent,
                "instruction": (
                    "Add one short spoken line of dialogue to each rewritten scene so it has "
                    "sound. Keep the action, location, time, mood and visual_prompt exactly as "
                    "they are; do not change anything else."
                ),
            },
        )
        wait_job(job["job_id"], "story rewrite", 420)
        document = api("GET", f"/api/projects/{project_id}/story")["document"]
        scenes = document["scenes"]
        still_silent = [
            scene["id"]
            for scene in scenes
            if not (scene.get("dialogue") or (scene.get("narration") or "").strip())
        ]
        require("every scene has speech", not still_silent, f"still silent: {still_silent}")
        step("story rewrite (silent scenes)", time.monotonic() - t0, scenes=",".join(silent))

    # 2. Character reference sheets -----------------------------------------
    reference_ids: dict[str, str] = {}
    t0 = time.monotonic()
    for character in characters:
        asset, provider, seconds = generate(
            project_id,
            f"/api/projects/{project_id}/characters/{character['id']}/image",
            "character_reference",
            scene_id=None,
            timeout=420,
            provider=IMAGE_PROVIDER,
        )
        reference_ids[character["id"]] = asset["id"]
        log(f"    {character['id']} ({character['name']}): {asset['id']} {asset.get('width')}x{asset.get('height')}")
    step("character references", time.monotonic() - t0, count=len(reference_ids), provider=IMAGE_PROVIDER)

    # 3. Scene stills --------------------------------------------------------
    t0 = time.monotonic()
    for scene in scenes:
        asset, provider, seconds = generate(
            project_id,
            f"/api/projects/{project_id}/scenes/{scene['id']}/image",
            "scene_image",
            scene_id=scene["id"],
            timeout=420,
            provider=IMAGE_PROVIDER,
        )
        api("POST", f"/api/projects/{project_id}/media/{asset['id']}/approve")
        log(f"    {scene['id']}: {asset['id']} {asset.get('width')}x{asset.get('height')} approved")
    step("scene images", time.monotonic() - t0, count=len(scenes), provider=IMAGE_PROVIDER)

    # 4. Clips ---------------------------------------------------------------
    t0 = time.monotonic()
    clip_ids: dict[str, str] = {}
    for scene in scenes:
        asset, provider, seconds = generate(
            project_id,
            f"/api/projects/{project_id}/scenes/{scene['id']}/video",
            "scene_clip",
            scene_id=scene["id"],
            timeout=1800,
            provider=VIDEO_PROVIDER,
        )
        api("POST", f"/api/projects/{project_id}/media/{asset['id']}/approve")
        clip_ids[scene["id"]] = asset["id"]
        log(
            f"    {scene['id']}: {asset['id']} {asset.get('width')}x{asset.get('height')} "
            f"{asset.get('duration_sec')}s ({seconds:.0f}s to generate) approved"
        )
    step("scene clips", time.monotonic() - t0, count=len(clip_ids), provider=VIDEO_PROVIDER)

    # 5. Dialogue in VoiceStudio, then subtitles -----------------------------
    t0 = time.monotonic()
    line_takes: dict[str, list[dict]] = {}
    narration_ids: dict[str, str] = {}
    subtitle_ids: dict[str, str] = {}
    for scene in scenes:
        clip_sec = float(
            next(a for a in assets(project_id, "scene_clip", scene["id"]) if a["status"] == "approved")[
                "duration_sec"
            ]
        )
        dialogue = scene.get("dialogue") or []
        if dialogue:
            before = {asset["id"] for asset in assets(project_id, "voice_line", scene["id"])}
            job = api(
                "POST",
                f"/api/projects/{project_id}/scenes/{scene['id']}/lines",
                json={"indexes": []},
            )
            wait_job(job["job_id"], f"voice {scene['id']}", 900)
            takes = [
                asset
                for asset in assets(project_id, "voice_line", scene["id"])
                if asset["id"] not in before
            ]
            require(
                f"{scene['id']} line takes",
                len(takes) == len(dialogue),
                f"{len(takes)} takes for {len(dialogue)} lines",
            )
            for take in takes:
                options = take.get("settings") or {}
                index = options.get("line_index")
                require("take provider", take["provider"] == TTS_PROVIDER, take["provider"])
                require("take is approved", take["status"] == "approved", take["status"])
                path = data_dir / "projects" / project["dir_name"] / take["file_path"]
                stats = audio_stats(path)
                require(
                    f"{scene['id']} line {index} audible",
                    stats["max_db"] is not None and stats["max_db"] > -40,
                    str(stats),
                )
                require(
                    f"{scene['id']} line {index} length",
                    (take.get("duration_sec") or 0) >= 0.2,
                    str(take.get("duration_sec")),
                )
                require(
                    f"{scene['id']} line {index} language",
                    options.get("language") == spoken_language(take.get("prompt", "")),
                    f"{options.get('language')} for {take.get('prompt', '')[:40]!r}",
                )
                start = float(options.get("offset") or 0.0)
                heard = min(
                    float(options.get("trim_end") or take["duration_sec"]),
                    float(take["duration_sec"] or 0),
                ) - float(options.get("trim_start") or 0.0)
                require(
                    f"{scene['id']} line {index} fits the clip",
                    start + heard <= clip_sec + 0.05,
                    f"starts {start:.2f}s, lasts {heard:.2f}s, clip {clip_sec:.2f}s",
                )
            line_takes[scene["id"]] = takes
            log(
                f"    {scene['id']}: {len(takes)} VoiceStudio line(s) for "
                f"{', '.join(str(t['settings'].get('voice_name')) for t in takes)}"
            )
        else:
            asset, provider, seconds = generate(
                project_id,
                f"/api/projects/{project_id}/scenes/{scene['id']}/voice",
                "narration",
                scene_id=scene["id"],
                timeout=300,
                provider=TTS_PROVIDER,
                voice="",
            )
            api("POST", f"/api/projects/{project_id}/media/{asset['id']}/approve")
            narration_ids[scene["id"]] = asset["id"]
            path = data_dir / "projects" / project["dir_name"] / asset["file_path"]
            stats = audio_stats(path)
            require(
                f"{scene['id']} narration audible",
                stats["max_db"] is not None and stats["max_db"] > -40,
                str(stats),
            )
            require(
                f"{scene['id']} narration fits the clip",
                (asset.get("duration_sec") or 0) <= clip_sec + 0.05,
                f"{asset.get('duration_sec')}s narration for a {clip_sec}s clip",
            )
            log(f"    {scene['id']}: narration {asset.get('duration_sec')}s ({provider}) approved")

        subtitles = api("POST", f"/api/projects/{project_id}/scenes/{scene['id']}/subtitles", json={})
        cues = subtitles["text"].count("-->")
        require("subtitle cues", cues >= 1, f"{scene['id']} has no SRT cues")
        if dialogue:
            require(
                f"{scene['id']} one cue per line",
                cues >= len(dialogue),
                f"{cues} cues for {len(dialogue)} lines",
            )
        subtitle_ids[scene["id"]] = subtitles["asset"]["id"]
        log(f"    {scene['id']}: {cues} subtitle cues")
    step(
        "dialogue + subtitles",
        time.monotonic() - t0,
        lines=sum(len(takes) for takes in line_takes.values()),
        narrated=len(narration_ids),
        subtitled=len(subtitle_ids),
        provider=TTS_PROVIDER,
    )

    # Every speaking character must own a VoiceStudio profile by now.
    voices = api("GET", f"/api/projects/{project_id}/voices")
    profiles = {item["id"]: item.get("profile") for item in voices["characters"]}
    speakers = {
        line["character_id"]
        for scene in scenes
        for line in (scene.get("dialogue") or [])
        if line.get("character_id")
    }
    for character_id in sorted(speakers):
        require(
            f"voice profile for {character_id}",
            bool((profiles.get(character_id) or {}).get("voice_id")),
            str(profiles.get(character_id)),
        )
    log(f"    profiles: {len([p for p in profiles.values() if p])}/{len(characters)} character(s)")

    # 6. Background music ----------------------------------------------------
    t0 = time.monotonic()
    music = api(
        "POST",
        f"/api/projects/{project_id}/music",
        json={"provider": MUSIC_PROVIDER, "style": f"{document.get('title', '')} — warm, restrained"},
    )
    music_job = wait_job(music["job_id"], "music", 180)
    music_asset = music_job.get("result") or {}
    require("music audible", (music_asset.get("max_db") or -999) > -60, str(music_asset))
    api("POST", f"/api/projects/{project_id}/media/{music_asset['asset_id']}/approve")
    step("music bed", time.monotonic() - t0, provider=MUSIC_PROVIDER, max_db=music_asset.get("max_db"))

    # 7. Render --------------------------------------------------------------
    t0 = time.monotonic()
    job = api("POST", f"/api/projects/{project_id}/render")
    finished = wait_job(job["job_id"], "render", 900)
    rendered = finished.get("result") or {}
    exports = api("GET", f"/api/projects/{project_id}/exports")["exports"]
    require("one export", bool(exports), "render finished but no export asset was registered")
    export = exports[0]
    path = data_dir / "projects" / project["dir_name"] / export["file_path"]
    require("export file on disk", path.is_file(), str(path))

    probe = subprocess.run(
        [
            "ffprobe", "-v", "error",
            "-show_entries", "format=duration:stream=codec_type,codec_name,width,height",
            "-of", "json", str(path),
        ],
        capture_output=True, text=True, check=True,
    )
    info = json.loads(probe.stdout)
    video = next((s for s in info["streams"] if s["codec_type"] == "video"), None)
    audio = next((s for s in info["streams"] if s["codec_type"] == "audio"), None)
    subtitles = next((s for s in info["streams"] if s["codec_type"] == "subtitle"), None)
    duration = float(info["format"].get("duration") or 0)
    require("video stream", video is not None, str(info))
    require("frame size", (video["width"], video["height"]) == (1080, 1920),
            f"{video['width']}x{video['height']}")
    require("audio stream", audio is not None, "the MP4 has no audio track")
    require("subtitle stream", subtitles is not None, "the MP4 has no subtitle track")
    require("duration", duration > 1.0, f"{duration}s")

    # Audible foreground, not just an AAC stream full of zeros.
    export_stats = audio_stats(path)
    require("export is audible", (export_stats["max_db"] or -999) > -40, str(export_stats))
    require("export has a music bed", rendered.get("music") is True, str(rendered))
    require("export used the approved bed", rendered.get("music_auto") is False, str(rendered))
    size_mb = path.stat().st_size / (1024 * 1024)
    step(
        "render",
        time.monotonic() - t0,
        export=export["id"],
        duration_sec=round(duration, 2),
        size_mb=round(size_mb, 2),
        video_codec=video["codec_name"],
        audio_codec=audio["codec_name"],
        mean_db=export_stats["mean_db"],
        max_db=export_stats["max_db"],
    )

    # 8. Flow, stage, timings ------------------------------------------------
    flow = api("GET", f"/api/projects/{project_id}/flow")
    steps = {item["id"]: item for item in flow["steps"]}
    not_done = [step_id for step_id, item in steps.items() if not item.get("done")]
    require("all flow steps done", not not_done, f"not done: {not_done}")
    project_now = api("GET", f"/api/projects/{project_id}")
    require("project completed", project_now["stage"] == "COMPLETED", project_now["stage"])

    jobs = api("GET", f"/api/jobs?project_id={project_id}&limit=100")["jobs"]
    completed = [item for item in jobs if item["status"] == "completed"]
    require("jobs recorded", bool(completed), "no completed jobs in the history")
    missing_timing = [
        item["id"] for item in completed if not item.get("duration_ms")
    ]
    require("every completed job has a measured runtime", not missing_timing, str(missing_timing))

    # No stale mock asset may have slipped into the pipeline.
    all_assets = api("GET", f"/api/projects/{project_id}/media")["assets"]
    mocked = sorted({a["asset_type"] for a in all_assets if a.get("provider") == "mock"})
    require("no mock assets", not mocked, f"used by {mocked}")

    report.update(
        project_id=project_id,
        dir_name=project["dir_name"],
        title=document["title"],
        scenes=[scene["id"] for scene in scenes],
        characters={c["id"]: c["name"] for c in characters},
        voices={character_id: (profiles.get(character_id) or {}).get("voice_name")
                for character_id in sorted(speakers)},
        audio={
            "mean_db": export_stats["mean_db"],
            "max_db": export_stats["max_db"],
            "lines": sum(len(takes) for takes in line_takes.values()),
            "narration": len(narration_ids),
            "music": rendered.get("music"),
        },
        timing={"jobs": len(completed), "total_ms": sum(item.get("duration_ms") or 0 for item in completed)},
        export={
            "id": export["id"],
            "file_path": str(path),
            "duration_sec": round(duration, 2),
            "size_mb": round(size_mb, 2),
            "video_codec": video["codec_name"],
            "audio_codec": audio["codec_name"],
            "subtitle_codec": subtitles["codec_name"],
        },
        total_seconds=round(time.monotonic() - started_at, 1),
        ok=True,
    )
    REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
    REPORT_PATH.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")

    log("")
    log(f"DONE in {report['total_seconds']:.0f}s · {document['title']}")
    log(
        f"MP4: {path} ({size_mb:.2f} MB, {duration:.1f}s, 1080x1920, "
        f"audio {audio['codec_name']} {export_stats['mean_db']} dB mean / "
        f"{export_stats['max_db']} dB peak, subs {subtitles['codec_name']})"
    )
    log(f"report: {REPORT_PATH}")
    log(f"open:   {BASE}/?project={project_id}")
    return 0


def cleanup_failed() -> None:
    """A failed run leaves a half-made project behind unless ADS_E2E_KEEP=1."""
    project_id = run.get("project_id")
    if not project_id or KEEP_FAILED:
        if project_id:
            log(f"kept the failed project for review: {BASE}/?project={project_id}")
        return
    try:
        response = client.delete(f"/api/projects/{project_id}")
        note = "" if response.status_code < 400 else f" (status {response.status_code})"
        log(
            f"trashed the failed project {project_id}{note}; "
            "set ADS_E2E_KEEP=1 to inspect it instead"
        )
    except Exception as exc:  # noqa: BLE001 - cleanup must not hide the failure
        log(f"could not clean up the failed project: {exc}")


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:  # noqa: BLE001 - one clear failure line for the run
        log(f"FAILED: {exc}")
        report.update(ok=False, error=str(exc), total_seconds=round(time.monotonic() - started_at, 1))
        REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
        REPORT_PATH.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
        cleanup_failed()
        raise SystemExit(1)
