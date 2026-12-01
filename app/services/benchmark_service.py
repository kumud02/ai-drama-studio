"""Local generation benchmarks and estimated generation times.

A benchmark row is written after a successful image or clip job, from the real
job duration and the resolution the provider reported. Estimates are the median
of matching local rows, never a universal hardcoded number: with no history the
answer is ``None`` and the UI says "Unknown".
"""

from __future__ import annotations

import statistics

from ..config import Settings
from ..database import get_db, utcnow

KINDS = {"scene_image": "image", "character_image": "image", "scene_clip": "video"}
MAX_ROWS = 20


def record(
    settings: Settings,
    model_id: str,
    kind: str,
    *,
    width: int = 0,
    height: int = 0,
    frames: int = 0,
    duration_ms: int = 0,
    variant: str = "",
) -> int | None:
    """Store one measured run; ignore empty/zero rows."""
    model_id = str(model_id or "").strip()
    kind = str(kind or "").strip()
    if not model_id or not kind or duration_ms <= 0:
        return None
    with get_db(settings) as conn:
        cursor = conn.execute(
            "INSERT INTO model_benchmarks "
            "(model_id, variant, kind, width, height, frames, duration_ms, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                model_id,
                str(variant or "")[:160],
                kind,
                max(0, int(width)),
                max(0, int(height)),
                max(0, int(frames)),
                int(duration_ms),
                utcnow(),
            ),
        )
        return int(cursor.lastrowid)


def record_job(settings: Settings, job_id: str, result: dict, duration_ms: int) -> int | None:
    """Record a finished job, if it produced an image or a clip."""
    try:
        with get_db(settings) as conn:
            row = conn.execute(
                "SELECT kind FROM generation_jobs WHERE id = ?", (job_id,)
            ).fetchone()
    except Exception:  # noqa: BLE001 - benchmarks must never break a job
        return None
    if row is None:
        return None
    kind = KINDS.get(row["kind"])
    provider = str((result or {}).get("provider") or "").strip()
    if not kind or not provider:
        return None
    return record(
        settings,
        provider,
        kind,
        width=int((result or {}).get("width") or 0),
        height=int((result or {}).get("height") or 0),
        frames=int((result or {}).get("frames") or 0),
        duration_ms=duration_ms,
        variant=str((result or {}).get("model") or ""),
    )


def _median(rows: list[int]) -> float:
    return round(statistics.median(rows) / 1000, 2)


def estimate(
    settings: Settings,
    model_id: str,
    kind: str,
    *,
    width: int = 0,
    height: int = 0,
    frames: int = 0,
) -> dict | None:
    """Median local runtime for this model and task, preferring exact settings."""
    with get_db(settings) as conn:
        rows = conn.execute(
            "SELECT duration_ms, width, height, frames FROM model_benchmarks "
            "WHERE model_id = ? AND kind = ? ORDER BY id DESC LIMIT ?",
            (model_id, kind, MAX_ROWS),
        ).fetchall()
    if not rows:
        return None
    exact = [
        row["duration_ms"]
        for row in rows
        if (not width or row["width"] == width)
        and (not height or row["height"] == height)
        and (not frames or row["frames"] == frames)
    ]
    chosen = exact or [row["duration_ms"] for row in rows]
    return {
        "seconds": _median(chosen),
        "samples": len(chosen),
        "basis": "exact" if exact else "model",
    }


def list_benchmarks(
    settings: Settings, *, model_id: str = "", kind: str = "", limit: int = 50
) -> list[dict]:
    sql = "SELECT * FROM model_benchmarks"
    where: list[str] = []
    params: list[object] = []
    if model_id:
        where.append("model_id = ?")
        params.append(model_id)
    if kind:
        where.append("kind = ?")
        params.append(kind)
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY id DESC LIMIT ?"
    params.append(max(1, min(limit, 200)))
    with get_db(settings) as conn:
        rows = conn.execute(sql, params).fetchall()
    return [dict(row) for row in rows]


def estimate_text(estimate_info: dict | None) -> str:
    if not estimate_info:
        return "Unknown (no local benchmark yet)"
    return (
        f"~{estimate_info['seconds']:.1f}s from {estimate_info['samples']} local run"
        f"{'s' if estimate_info['samples'] != 1 else ''}"
    )
