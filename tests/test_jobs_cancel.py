"""Cancel and reset: every long step must be stoppable from the UI."""

from __future__ import annotations

import json
import threading
import time

import httpx
import pytest

from app.database import init_db
from app.services import job_service, story_service


def _wait_for(predicate, timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return False


def test_queued_job_cancels_immediately(settings):
    init_db(settings)
    job_id = job_service.create_job(settings, None, "scene_clip")

    job = job_service.cancel_job(settings, job_id)

    assert job["status"] == "cancelled"


def test_running_job_stops_at_its_next_checkpoint(settings):
    init_db(settings)
    job_id = job_service.create_job(settings, None, "scene_clip")
    started = threading.Event()

    def worker():
        started.set()
        while True:
            job_service.check_cancel()
            time.sleep(0.01)

    job_service.run_async(settings, job_id, worker)
    assert started.wait(5), "the job never started"
    assert job_service.get_job(settings, job_id)["status"] == "running"

    job_service.cancel_job(settings, job_id)

    assert _wait_for(
        lambda: job_service.get_job(settings, job_id)["status"] == "cancelled"
    ), "the worker kept running after a cancel"


def test_pause_holds_a_running_job_until_resume(settings):
    init_db(settings)
    job_id = job_service.create_job(settings, None, "scene_clip")
    started = threading.Event()
    steps = {"n": 0}

    def worker():
        for _ in range(200):
            job_service.check_cancel()
            steps["n"] += 1
            started.set()
            time.sleep(0.02)
        return {"steps": 200}

    job_service.run_async(settings, job_id, worker)
    assert started.wait(5), "the job never started"
    assert job_service.pause_job(settings, job_id)["status"] == "paused"

    # The worker parks at its next checkpoint instead of running to the end.
    time.sleep(0.4)
    parked = steps["n"]
    time.sleep(0.4)
    assert job_service.get_job(settings, job_id)["status"] == "paused"
    assert steps["n"] == parked, "the worker kept working while paused"

    assert job_service.resume_job(settings, job_id)["status"] == "running"
    assert _wait_for(
        lambda: job_service.get_job(settings, job_id)["status"] == "completed",
        timeout=15,
    ), "the resumed job never finished"


def test_cancel_wins_over_a_paused_job(settings):
    init_db(settings)
    job_id = job_service.create_job(settings, None, "scene_clip")
    started = threading.Event()

    def worker():
        started.set()
        while True:
            job_service.check_cancel()
            time.sleep(0.01)

    job_service.run_async(settings, job_id, worker)
    assert started.wait(5)
    assert job_service.pause_job(settings, job_id)["status"] == "paused"
    time.sleep(0.2)

    assert job_service.cancel_job(settings, job_id)["status"] == "cancelled"
    assert _wait_for(
        lambda: not job_service.is_paused(job_id), timeout=5
    ), "a cancelled job stayed parked on its pause"


def test_a_paused_queued_job_does_not_hold_the_heavy_slot(settings):
    """Pause must not block the queue: the slot is only kept while working."""
    init_db(settings)
    runner = job_service.create_job(settings, None, "scene_clip")
    release = threading.Event()
    started = threading.Event()

    def first_worker():
        started.set()
        release.wait(10)
        return {}

    job_service.run_async(settings, runner, first_worker)
    assert started.wait(5)

    queued = job_service.create_job(settings, None, "scene_clip")
    assert _wait_for(
        lambda: job_service.get_job(settings, queued)["status"] == "queued", timeout=5
    )
    assert job_service.pause_job(settings, queued)["status"] == "paused"

    ran = threading.Event()
    third = job_service.create_job(settings, None, "scene_clip")

    def third_worker():
        ran.set()
        return {"ok": True}

    job_service.run_async(settings, third, third_worker)
    release.set()
    try:
        assert ran.wait(10), "the paused queued job held the slot"
    finally:
        release.set()
    job_service.cancel_job(settings, queued)


def test_pause_and_resume_endpoints(client, settings):
    running = job_service.create_job(settings, None, "scene_clip")
    job_service.update_job(
        settings, running, status="running", started_at="2026-01-01T00:00:00+00:00"
    )

    paused = client.post(f"/api/jobs/{running}/pause").json()
    assert paused["status"] == "paused"
    assert running in [job["id"] for job in client.get("/api/jobs/active").json()["jobs"]]

    resumed = client.post(f"/api/jobs/{running}/resume").json()
    assert resumed["status"] == "running"

    queued = job_service.create_job(settings, None, "story_generate")
    paused_queued = client.post(f"/api/jobs/{queued}/pause").json()
    assert paused_queued["status"] == "paused"
    assert client.post(f"/api/jobs/{queued}/resume").json()["status"] == "queued"

    assert client.post("/api/jobs/not-a-uuid/pause").status_code == 404
    missing = "00000000-0000-4000-8000-000000000000"
    assert client.post(f"/api/jobs/{missing}/resume").status_code == 404


def test_reset_frees_the_slot_for_a_wedged_engine(settings):
    """A hung engine ignores the cancel; Reset must not block the next job."""
    init_db(settings)
    wedged_id = job_service.create_job(settings, None, "scene_clip")
    started = threading.Event()
    release = threading.Event()

    def wedged_worker():
        started.set()
        release.wait(15)  # stands in for a native call that never returns
        return {}

    job_service.run_async(settings, wedged_id, wedged_worker)
    assert started.wait(5), "the wedged job never started"

    job = job_service.reset_job(settings, wedged_id)
    assert job["status"] == "cancelled"
    assert "reset" in job["error"].lower()

    next_id = job_service.create_job(settings, None, "scene_clip")
    ran = threading.Event()

    def next_worker():
        ran.set()
        return {"ok": True}

    job_service.run_async(settings, next_id, next_worker)
    try:
        assert ran.wait(5), "the next job waited behind the wedged one"
    finally:
        release.set()
    assert _wait_for(
        lambda: job_service.get_job(settings, next_id)["status"] == "completed"
    ), "the reset job's late return overwrote the next job"


def test_late_result_from_a_reset_job_is_discarded(settings):
    init_db(settings)
    job_id = job_service.create_job(settings, None, "scene_clip")
    started = threading.Event()
    release = threading.Event()

    def slow_worker():
        started.set()
        release.wait(5)
        return {"asset_id": "should-not-appear"}

    job_service.run_async(settings, job_id, slow_worker)
    assert started.wait(5)
    job_service.reset_job(settings, job_id)
    release.set()

    assert _wait_for(
        lambda: job_service.get_job(settings, job_id)["status"] == "cancelled"
    )
    job = job_service.get_job(settings, job_id)
    assert job["result"] is None
    assert "reset" in job["error"].lower()


def test_active_endpoint_lists_only_live_jobs(client, settings):
    done_id = job_service.create_job(settings, None, "story_generate")
    job_service.update_job(settings, done_id, status="completed")
    running_id = job_service.create_job(settings, None, "scene_clip")
    job_service.update_job(settings, running_id, status="running", message="Running")

    jobs = client.get("/api/jobs/active").json()["jobs"]

    assert [job["id"] for job in jobs] == [running_id]


def test_cancel_and_reset_endpoints(client, settings):
    queued = job_service.create_job(settings, None, "story_generate")
    assert client.post(f"/api/jobs/{queued}/cancel").json()["status"] == "cancelled"

    running = job_service.create_job(settings, None, "scene_clip")
    job_service.update_job(settings, running, status="running", message="Running")
    reset = client.post(f"/api/jobs/{running}/reset").json()
    assert reset["status"] == "cancelled"
    assert "reset" in reset["error"].lower()

    assert client.post("/api/jobs/not-a-uuid/cancel").status_code == 404
    missing = "00000000-0000-4000-8000-000000000000"
    assert client.post(f"/api/jobs/{missing}/reset").status_code == 404


def _patch_client(monkeypatch, chunks: bytes):
    transport = httpx.MockTransport(lambda request: httpx.Response(200, content=chunks))
    real_client = httpx.Client
    monkeypatch.setattr(
        story_service.httpx,
        "Client",
        lambda **kwargs: real_client(transport=transport, **kwargs),
    )


def test_ollama_stream_reassembles_chunks(monkeypatch, settings):
    chunks = b'{"response": "{\\"title\\":"}\n{"response": " \\"x\\"}"}\n'
    _patch_client(monkeypatch, chunks)

    text = story_service._ollama_generate(settings, "gemma3:4b", "prompt", 0.8)

    assert text == '{"title": "x"}'


def test_empty_ollama_answer_says_what_happened(monkeypatch, settings):
    chunks = b'{"response": ""}\n{"done": true, "done_reason": "length", "eval_count": 0}\n'
    _patch_client(monkeypatch, chunks)

    with pytest.raises(story_service.StoryGenerationError) as caught:
        story_service._ollama_generate(settings, "qwen3.5:4b", "prompt", 0.8)

    message = str(caught.value)
    assert "without returning any text" in message
    assert "done_reason: length" in message
    assert "thinking" in message


def test_a_cancel_does_not_wait_for_a_wedged_ollama(monkeypatch, settings):
    """The request lives on a helper thread, so Cancel returns immediately."""
    started = threading.Event()

    def wedged(settings_, model, prompt, temperature, attempt, job_id):
        started.set()
        time.sleep(10)  # stands in for a runner stuck before its first token
        return "late answer"

    monkeypatch.setattr(story_service, "_ollama_stream", wedged)
    calls = {"n": 0}

    def fake_check_cancel(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] >= 2:
            raise job_service.JobCancelled("Cancelled by user.")

    monkeypatch.setattr(job_service, "check_cancel", fake_check_cancel)

    started_at = time.monotonic()
    with pytest.raises(job_service.JobCancelled):
        story_service._ollama_generate(settings, "gemma4:12b", "prompt", 0.8)

    assert started.wait(2), "the request never reached Ollama"
    assert time.monotonic() - started_at < 3, "Cancel waited for the wedged request"


def test_ollama_payload_asks_for_streaming(monkeypatch, settings):
    seen = {}

    def handler(request):
        seen.update(json.loads(request.content))
        return httpx.Response(200, content=b'{"response": "ok"}\n')

    transport = httpx.MockTransport(handler)
    real_client = httpx.Client
    monkeypatch.setattr(
        story_service.httpx,
        "Client",
        lambda **kwargs: real_client(transport=transport, **kwargs),
    )

    story_service._ollama_generate(settings, "gemma3:4b", "prompt", 0.8)

    assert seen["stream"] is True
    assert seen["format"] == "json"
