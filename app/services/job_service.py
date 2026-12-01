"""Background generation jobs.

Long-running local work never blocks a browser request: the API returns a job
id and the UI polls `/api/jobs/{id}`. Only one heavy job runs at a time on this
16 GB machine; anything else waits as `queued`.
"""

from __future__ import annotations

import json
import signal
import subprocess
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from typing import Callable

from ..config import Settings
from ..database import get_db, utcnow
from . import ai_log_service, benchmark_service


class JobCancelled(RuntimeError):
    """The user cancelled or reset this job: the worker must stop now."""


class _HeavySlot:
    """One heavy job at a time, with an escape hatch for a wedged engine.

    A cancelled job can be stuck inside a native call that never returns (an
    MLX/Ollama runner, a hung FFmpeg). `abandon` frees the slot so the next job
    starts instead of waiting behind it forever; the wedged thread's late
    release is ignored because it no longer holds the slot.
    """

    def __init__(self) -> None:
        self._semaphore = threading.Semaphore(1)
        self._lock = threading.Lock()
        self._holder: str | None = None

    def acquire(self, job_id: str) -> None:
        self._semaphore.acquire()
        with self._lock:
            self._holder = job_id

    def release(self, job_id: str) -> None:
        with self._lock:
            if self._holder != job_id:
                return
            self._holder = None
        self._semaphore.release()

    def abandon(self, job_id: str) -> None:
        with self._lock:
            if self._holder != job_id:
                return
            self._holder = None
        self._semaphore.release()


_heavy_slot = _HeavySlot()
AI_JOB_KINDS = {
    "scene_image",
    "scene_clip",
    "scene_voice",
    "project_music",
    "scene_sfx",
    "lipsync",
}
_cancelled: set[str] = set()
_lock = threading.Lock()
_cancel_events: dict[str, threading.Event] = {}
# Set means "paused": the worker parks at its next checkpoint until resumed.
_pause_events: dict[str, threading.Event] = {}
_aborts: dict[str, list[Callable[[], None]]] = {}
_current = threading.local()
ACTIVE_STATUSES = ("queued", "running", "paused")


def current_job_id() -> str | None:
    return getattr(_current, "job_id", None)


def _now_iso() -> str:
    """Precise UTC timestamp for measuring job starts and finishes."""
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def _parse_time(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _mark_cancelled(job_id: str) -> None:
    """Record the cancel and wake a parked worker in one locked step.

    Doing both under one lock means a job finishing at the same moment cannot
    clean up between the two, which would leave the id marked cancelled forever.
    """
    with _lock:
        _cancelled.add(job_id)
        event = _cancel_events.get(job_id)
        if event is None:
            event = threading.Event()
            _cancel_events[job_id] = event
        event.set()
        paused = _pause_events.get(job_id)
        if paused is not None:
            paused.clear()


def is_cancelled(job_id: str | None = None) -> bool:
    job_id = job_id or current_job_id()
    if not job_id:
        return False
    with _lock:
        event = _cancel_events.get(job_id)
    return bool(event and event.is_set())


def _pause_event_for(job_id: str) -> threading.Event:
    """The pause event for a job; callers must not hold ``_lock``."""
    with _lock:
        event = _pause_events.get(job_id)
        if event is None:
            event = threading.Event()
            _pause_events[job_id] = event
        return event


def is_paused(job_id: str | None = None) -> bool:
    job_id = job_id or current_job_id()
    if not job_id:
        return False
    with _lock:
        event = _pause_events.get(job_id)
    return bool(event and event.is_set())


def check_cancel(job_id: str | None = None) -> None:
    """Raise JobCancelled when cancelled; hold the worker while paused.

    Pause is cooperative: the job stops at its next checkpoint (between scenes,
    between stages, between engine calls), so a call already in flight finishes
    first. ``run_process`` also parks the child process itself, which pauses
    FFmpeg and the local video workers mid-run. A cancel wakes a paused job
    immediately, so Cancel always wins over Pause.
    """
    job_id = job_id or current_job_id()
    if not job_id:
        return
    while True:
        with _lock:
            cancelled = _cancel_events.get(job_id)
            paused = _pause_events.get(job_id)
        if cancelled is not None and cancelled.is_set():
            raise JobCancelled("Cancelled by user.")
        if paused is None or not paused.is_set():
            return
        time.sleep(0.1)


def run_parallel(
    settings: Settings,
    items: list,
    worker: Callable[[object], dict],
    *,
    workers: int = 1,
    label: str = "Item",
    job_id: str | None = None,
) -> tuple[list[tuple[object, dict]], list[tuple[object, Exception]]]:
    """Run ``worker(item)`` for every item, sequentially or on a small thread pool.

    Returns ``(succeeded, failed)`` as ``(item, value)`` pairs in input order.
    Cancellation propagates; every other exception is handed back to the caller,
    which knows whether it fails one item or the whole run. Progress is recorded
    here because the worker threads have no job id of their own.
    """
    job_id = job_id or current_job_id()
    total = len(items)
    succeeded: list[tuple[object, dict]] = []
    failed: list[tuple[object, Exception]] = []
    lock = threading.Lock()
    done = 0

    def task(item) -> None:
        nonlocal done
        check_cancel(job_id)
        try:
            value = worker(item)
        except JobCancelled:
            raise
        except Exception as exc:  # noqa: BLE001 - the caller classifies it
            with lock:
                failed.append((item, exc))
        else:
            with lock:
                succeeded.append((item, value))
        # Record inside the same lock that assigns `done`, so progress writes
        # reach the database in order even when items finish out of order.
        with lock:
            done += 1
            note = f"{label} {done}/{total} \u00b7 {item}"
            set_progress(settings, note, done, total, job_id=job_id)

    if workers <= 1 or total <= 1:
        for item in items:
            task(item)
    else:
        with ThreadPoolExecutor(max_workers=min(workers, total)) as pool:
            list(pool.map(task, items))

    order = {item: index for index, item in enumerate(items)}
    succeeded.sort(key=lambda pair: order[pair[0]])
    failed.sort(key=lambda pair: order[pair[0]])
    return succeeded, failed


def register_abort(callback: Callable[[], None], job_id: str | None = None) -> None:
    """Arrange for `callback` to run when the job is cancelled.

    Used for blocking calls a poll loop cannot interrupt: closing the HTTP
    client aborts a hanging Ollama request, terminating a process kills an
    FFmpeg run.
    """
    job_id = job_id or current_job_id()
    if not job_id:
        return
    with _lock:
        _aborts.setdefault(job_id, []).append(callback)


def unregister_abort(callback: Callable[[], None], job_id: str | None = None) -> None:
    job_id = job_id or current_job_id()
    if not job_id:
        return
    with _lock:
        callbacks = _aborts.get(job_id)
        if not callbacks:
            return
        try:
            callbacks.remove(callback)
        except ValueError:
            return
        if not callbacks:
            _aborts.pop(job_id, None)


def _fire_aborts(job_id: str) -> None:
    with _lock:
        callbacks = _aborts.pop(job_id, [])
    for callback in callbacks:
        try:
            callback()
        except Exception:  # noqa: BLE001 - aborting is best effort
            pass


def _terminate(process: subprocess.Popen) -> None:
    if process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(timeout=3)
    except subprocess.TimeoutExpired:
        process.kill()
        try:
            process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            pass


def run_process(
    args: list[str], *, timeout: float, text: bool = False, **popen_kwargs
) -> subprocess.CompletedProcess:
    """Run a child process; stop it when the current job is cancelled."""
    job_id = current_job_id()
    if job_id is None:
        return subprocess.run(args, timeout=timeout, text=text, check=False, **popen_kwargs)
    process = subprocess.Popen(args, text=text, **popen_kwargs)
    register_abort(process.terminate, job_id)
    deadline = time.monotonic() + timeout
    paused_at: float | None = None
    try:
        while process.poll() is None:
            if is_cancelled(job_id):
                _terminate(process)
                raise JobCancelled("Cancelled by user.")
            if is_paused(job_id):
                # Park the engine itself, not just the caller's wait: FFmpeg and
                # the local workers then hold their state instead of burning CPU.
                if paused_at is None:
                    paused_at = time.monotonic()
                    _send_signal(process, "SIGSTOP")
                time.sleep(0.1)
                continue
            if paused_at is not None:
                _send_signal(process, "SIGCONT")
                deadline += time.monotonic() - paused_at
                paused_at = None
            if time.monotonic() > deadline:
                _terminate(process)
                raise subprocess.TimeoutExpired(args, timeout)
            time.sleep(0.05)
        stdout, stderr = process.communicate()
    finally:
        if paused_at is not None:
            _send_signal(process, "SIGCONT")
        unregister_abort(process.terminate, job_id)
    return subprocess.CompletedProcess(args, process.returncode, stdout, stderr)


def _send_signal(process: subprocess.Popen, name: str) -> None:
    """Suspend/resume a child process where the platform supports it."""
    number = getattr(signal, name, None)
    if number is None or process.poll() is not None:
        return
    try:
        process.send_signal(number)
    except (OSError, ValueError):
        pass


def create_job(settings: Settings, project_id: str | None, kind: str, message: str = "") -> str:
    job_id = str(uuid.uuid4())
    now = utcnow()
    with get_db(settings) as conn:
        conn.execute(
            """
            INSERT INTO generation_jobs
                (id, project_id, kind, status, message, error, result, created_at, updated_at)
            VALUES (?, ?, ?, 'queued', ?, '', '', ?, ?)
            """,
            (job_id, project_id, kind, message, now, now),
        )
    return job_id


def update_job(settings: Settings, job_id: str, **fields) -> None:
    if not fields:
        return
    fields["updated_at"] = utcnow()
    assignments = ", ".join(f"{column} = ?" for column in fields)
    with get_db(settings) as conn:
        conn.execute(
            f"UPDATE generation_jobs SET {assignments} WHERE id = ?",
            list(fields.values()) + [job_id],
        )


def update_active_job(settings: Settings, job_id: str, **fields) -> bool:
    """Update a job only while it is still queued, running or paused.

    Pause, resume and cancel read the status before writing it. A job can finish
    in between; without this guard the write would resurrect a closed job as
    "paused" or "running". Returns whether the row was still active.
    """
    if not fields:
        return False
    fields["updated_at"] = utcnow()
    assignments = ", ".join(f"{column} = ?" for column in fields)
    statuses = ", ".join("?" for _ in ACTIVE_STATUSES)
    with get_db(settings) as conn:
        cursor = conn.execute(
            f"UPDATE generation_jobs SET {assignments} "
            f"WHERE id = ? AND status IN ({statuses})",
            list(fields.values()) + [job_id, *ACTIVE_STATUSES],
        )
        return cursor.rowcount > 0


def _finish_job(
    settings: Settings, job_id: str, duration_ms: int, **fields
) -> None:
    """Close a job with one measured runtime, including its finish time."""
    fields["finished_at"] = _now_iso()
    fields["duration_ms"] = max(0, int(duration_ms))
    update_job(settings, job_id, **fields)


def set_progress(
    settings: Settings,
    note: str = "",
    done: int = 0,
    total: int = 0,
    job_id: str | None = None,
) -> None:
    """Record live progress for the active job; the console renders it.

    `total` makes the bar determinate (done/total); without it the bar stays
    indeterminate and only `note` (e.g. "142 words written") changes.
    """
    job_id = job_id or current_job_id()
    if not job_id:
        return
    note = note[:200]
    determinate = total > 0
    if determinate:
        done = max(0, min(done, total))
    # Batch workers call this per item and the console polls every 4 s, so an
    # unchanged note would otherwise be a constant stream of UPDATEs.
    with get_db(settings) as conn:
        row = conn.execute(
            "SELECT progress_note, progress_done, progress_total "
            "FROM generation_jobs WHERE id = ?",
            (job_id,),
        ).fetchone()
        if row is None:
            return
        if determinate:
            if (
                row["progress_note"] == note
                and row["progress_done"] == done
                and row["progress_total"] == total
            ):
                return
            fields: dict[str, object] = {
                "progress_note": note,
                "progress_done": done,
                "progress_total": total,
            }
        else:
            if row["progress_note"] == note:
                return
            fields = {"progress_note": note}
        fields["updated_at"] = utcnow()
        assignments = ", ".join(f"{column} = ?" for column in fields)
        conn.execute(
            f"UPDATE generation_jobs SET {assignments} WHERE id = ?",
            list(fields.values()) + [job_id],
        )


def _decorate_job(job: dict) -> dict:
    """Add live elapsed/queue values without changing the stored job."""
    status = job.get("status")
    created = _parse_time(job.get("created_at"))
    started = _parse_time(job.get("started_at"))
    now = datetime.now(timezone.utc)
    if status in ACTIVE_STATUSES:
        anchor = started or created
        job["elapsed_ms"] = (
            max(0, int((now - anchor).total_seconds() * 1000)) if anchor else 0
        )
    else:
        job["elapsed_ms"] = int(job.get("duration_ms") or 0)
    if started and created:
        job["queue_ms"] = max(0, int((started - created).total_seconds() * 1000))
    elif status == "queued" and created:
        job["queue_ms"] = max(0, int((now - created).total_seconds() * 1000))
    else:
        job["queue_ms"] = 0
    return job


def get_job(settings: Settings, job_id: str) -> dict | None:
    with get_db(settings) as conn:
        row = conn.execute("SELECT * FROM generation_jobs WHERE id = ?", (job_id,)).fetchone()
    if row is None:
        return None
    job = dict(row)
    job["result"] = json.loads(job["result"]) if job.get("result") else None
    return _decorate_job(job)


def list_jobs(
    settings: Settings, project_id: str | None = None, limit: int = 25
) -> list[dict]:
    """Recent jobs for the history panel, newest first."""
    sql = "SELECT * FROM generation_jobs"
    params: list[object] = []
    if project_id:
        sql += " WHERE project_id = ?"
        params.append(project_id)
    sql += " ORDER BY created_at DESC LIMIT ?"
    params.append(max(1, min(limit, 100)))
    with get_db(settings) as conn:
        rows = conn.execute(sql, params).fetchall()
    jobs = []
    for row in rows:
        job = dict(row)
        job["result"] = json.loads(job["result"]) if job.get("result") else None
        jobs.append(_decorate_job(job))
    return jobs


def was_cancelled(job_id: str) -> bool:
    with _lock:
        return job_id in _cancelled


def cancel_job(settings: Settings, job_id: str) -> dict | None:
    """Ask a queued or running job to stop.

    Queued jobs stop immediately. Running jobs are asked to stop: the worker
    checks between steps, and blocking calls (Ollama streaming, FFmpeg, the LTX
    worker) are aborted. Use `reset_job` when the engine ignores the request.
    """
    job = get_job(settings, job_id)
    if job is None:
        return None
    status = job["status"]
    if status not in ACTIVE_STATUSES:
        return job
    # Release a parked worker so it sees the cancel instead of sleeping on.
    _mark_cancelled(job_id)
    if status in ("queued", "paused"):
        _finish_job(settings, job_id, 0, status="cancelled", message="Cancelled")
    else:
        update_active_job(settings, job_id, message="Cancelling…")
    _fire_aborts(job_id)
    return get_job(settings, job_id)


def pause_job(settings: Settings, job_id: str) -> dict | None:
    """Hold a queued or running job at its next checkpoint.

    A running engine call finishes first; the job then waits with its progress
    and partial work intact until it is resumed. Everything a job already
    produced stays as it was.
    """
    job = get_job(settings, job_id)
    if job is None:
        return None
    if job["status"] not in ("queued", "running"):
        return job
    _pause_event_for(job_id).set()
    # The message keeps naming the work; the status carries "paused".
    if not update_active_job(settings, job_id, status="paused"):
        # It finished between the read and the pause: drop the orphan event.
        with _lock:
            _pause_events.pop(job_id, None)
    return get_job(settings, job_id)


def resume_job(settings: Settings, job_id: str) -> dict | None:
    """Let a paused job continue exactly where it stopped."""
    job = get_job(settings, job_id)
    if job is None:
        return None
    if job["status"] != "paused":
        return job
    _pause_event_for(job_id).clear()
    # A job paused before it started still waits for the heavy slot.
    update_active_job(
        settings, job_id, status="running" if job.get("started_at") else "queued"
    )
    return get_job(settings, job_id)


def reset_job(settings: Settings, job_id: str) -> dict | None:
    """Stop waiting for a job now, even if its engine never returns.

    The job is closed as `cancelled`, the heavy-job slot is freed so the queue
    moves on, and any late result from a wedged engine is discarded.
    """
    job = get_job(settings, job_id)
    if job is None:
        return None
    if job["status"] in ACTIVE_STATUSES:
        _mark_cancelled(job_id)
        _fire_aborts(job_id)
        _heavy_slot.abandon(job_id)
        _finish_job(
            settings,
            job_id,
            int(job.get("elapsed_ms") or 0) if job["status"] == "running" else 0,
            status="cancelled",
            message="Reset",
            error="Reset by the user: the app stopped waiting for this job.",
        )
    return get_job(settings, job_id)


def active_jobs(settings: Settings) -> list[dict]:
    """Jobs the UI can still cancel, pause or resume (also after a reload)."""
    with get_db(settings) as conn:
        rows = conn.execute(
            "SELECT id FROM generation_jobs "
            "WHERE status IN ('queued', 'running', 'paused') ORDER BY created_at"
        ).fetchall()
    jobs = []
    for row in rows:
        job = get_job(settings, row["id"])
        if job is not None:
            jobs.append(job)
    return jobs


STALE_JOB_MESSAGE = (
    "Interrupted: the server restarted while this job was running, so its result was "
    "lost. Run the generation again."
)


def recover_stale_jobs(settings: Settings) -> int:
    """Fail jobs left queued/running by a previous process.

    Worker threads live in memory, so after a restart nothing will ever finish
    those rows. Called once at startup so the UI never shows a job stuck on
    "running" forever.
    """
    now = _now_iso()
    with get_db(settings) as conn:
        stale = conn.execute(
            "SELECT id, created_at, started_at FROM generation_jobs "
            "WHERE status IN ('queued', 'running', 'paused')"
        ).fetchall()
        for row in stale:
            started = _parse_time(row["started_at"])
            anchor = started or _parse_time(row["created_at"])
            duration = (
                max(0, int((datetime.now(timezone.utc) - anchor).total_seconds() * 1000))
                if anchor and started
                else 0
            )
            conn.execute(
                "UPDATE generation_jobs SET status = 'failed', message = 'Failed', "
                "error = ?, finished_at = ?, duration_ms = ?, updated_at = ? "
                "WHERE id = ?",
                (STALE_JOB_MESSAGE, now, duration, now, row["id"]),
            )
    return len(stale)


def run_async(settings: Settings, job_id: str, worker: Callable[[], dict]) -> None:
    thread = threading.Thread(target=_run, args=(settings, job_id, worker), daemon=True)
    thread.start()



def _log_ai_job(
    settings: Settings,
    job_id: str,
    started: float,
    result: dict | None = None,
    error: str = "",
    duration_ms: int | None = None,
) -> None:
    """Record engine output for image/clip/narration/music/sfx/lip-sync jobs."""
    try:
        with get_db(settings) as conn:
            job = conn.execute(
                "SELECT * FROM generation_jobs WHERE id = ?", (job_id,)
            ).fetchone()
            if job is None or job["kind"] not in AI_JOB_KINDS:
                return
            payload = result
            if payload is None:
                try:
                    payload = json.loads(job["result"] or "{}")
                except json.JSONDecodeError:
                    payload = {}
            asset_id = payload.get("asset_id") or payload.get("clip_asset_id") or ""
            asset = None
            if asset_id:
                asset = conn.execute(
                    "SELECT * FROM media_assets WHERE id = ?", (asset_id,)
                ).fetchone()
    except Exception:  # noqa: BLE001 - logging must never break a job
        return
    if duration_ms is None:
        duration_ms = int((time.monotonic() - started) * 1000)
    if asset is not None:
        seconds = asset["duration_sec"]
        response = asset["file_path"]
        if seconds:
            response += f" · {seconds:.1f}s"
        ai_log_service.record(
            settings,
            project_id=job["project_id"],
            kind=job["kind"],
            provider=asset["provider"] or job["kind"],
            model=asset["model"] or "",
            request=asset["prompt"] or payload.get("prompt", ""),
            response=response,
            error=error or job["error"],
            duration_ms=duration_ms,
        )
        return
    ai_log_service.record(
        settings,
        project_id=job["project_id"],
        kind=job["kind"],
        provider=payload.get("provider", job["kind"]),
        model=payload.get("model", ""),
        request=payload.get("prompt", job["message"] or ""),
        response=json.dumps(payload, ensure_ascii=False)[:4000] if payload else "",
        error=error or job["error"],
        duration_ms=duration_ms,
    )


def _acquire_slot(job_id: str) -> None:
    """Take the heavy slot, but never hold it while this job is paused."""
    while True:
        _heavy_slot.acquire(job_id)
        if was_cancelled(job_id) or not is_paused(job_id):
            return
        _heavy_slot.release(job_id)
        time.sleep(0.1)


def _run(settings: Settings, job_id: str, worker: Callable[[], dict]) -> None:
    if was_cancelled(job_id):
        return
    _acquire_slot(job_id)
    # Measure execution, not queue wait; queue time is exposed separately.
    started = time.monotonic()
    try:
        if was_cancelled(job_id):
            return
        _current.job_id = job_id
        # A job paused before it started parks here until it is resumed.
        check_cancel(job_id)
        # Keep the descriptive message ("Clip for scene-001 (ltx-video)") so the
        # UI can say what is actually running.
        update_job(settings, job_id, status="running", started_at=_now_iso())
        try:
            result = worker() or {}
            duration_ms = int((time.monotonic() - started) * 1000)
            if _closed_while_working(settings, job_id):
                return
            _log_ai_job(settings, job_id, started, result, "", duration_ms)
            try:
                benchmark_service.record_job(settings, job_id, result, duration_ms)
            except Exception:  # noqa: BLE001 - a benchmark must never fail a job
                pass
            _finish_job(
                settings,
                job_id,
                duration_ms,
                status="completed",
                message="Completed",
                result=json.dumps(result, ensure_ascii=False),
            )
        except JobCancelled:
            duration_ms = int((time.monotonic() - started) * 1000)
            if not _closed_while_working(settings, job_id):
                _finish_job(
                    settings, job_id, duration_ms, status="cancelled", message="Cancelled"
                )
        except Exception as exc:  # noqa: BLE001 - surfaced to the UI as job error
            duration_ms = int((time.monotonic() - started) * 1000)
            if _closed_while_working(settings, job_id):
                return
            _log_ai_job(settings, job_id, started, None, str(exc), duration_ms)
            _finish_job(
                settings,
                job_id,
                duration_ms,
                status="failed",
                message="Failed",
                error=str(exc),
            )
    finally:
        _current.job_id = None
        with _lock:
            _cancel_events.pop(job_id, None)
            _pause_events.pop(job_id, None)
            _aborts.pop(job_id, None)
            _cancelled.discard(job_id)
        _heavy_slot.release(job_id)


def _closed_while_working(settings: Settings, job_id: str) -> bool:
    """True when the job was reset/cancelled while the worker was still going."""
    job = get_job(settings, job_id)
    return bool(job and job["status"] == "cancelled")
