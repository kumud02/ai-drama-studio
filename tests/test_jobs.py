import sqlite3

from app.database import init_db
from app.main import create_app
from app.services import job_service


def test_running_job_is_failed_after_restart(client, settings):
    job_id = job_service.create_job(settings, None, "story_generate", "Queued")
    job_service.update_job(settings, job_id, status="running", message="Running")

    create_app(settings)  # simulates stopping and starting the server

    job = client.get(f"/api/jobs/{job_id}").json()
    assert job["status"] == "failed"
    assert "restart" in job["error"].lower()


def test_queued_job_is_failed_after_restart(settings):
    init_db(settings)
    job_id = job_service.create_job(settings, None, "story_generate", "Queued")

    create_app(settings)

    assert job_service.get_job(settings, job_id)["status"] == "failed"


def test_unchanged_progress_is_not_written_again(settings):
    """A batch worker repeats notes; repeating one must not touch the row."""
    init_db(settings)
    job_id = job_service.create_job(settings, None, "scene_image", "Queued")
    job_service.set_progress(settings, "Scene 1/3", 1, 3, job_id=job_id)

    watch = sqlite3.connect(settings.db_path)
    try:
        before = watch.execute("PRAGMA data_version").fetchone()[0]
        job_service.set_progress(settings, "Scene 1/3", 1, 3, job_id=job_id)
        assert watch.execute("PRAGMA data_version").fetchone()[0] == before

        job_service.set_progress(settings, "Scene 2/3", 2, 3, job_id=job_id)
        assert watch.execute("PRAGMA data_version").fetchone()[0] != before
    finally:
        watch.close()

    job = job_service.get_job(settings, job_id)
    assert (job["progress_note"], job["progress_done"], job["progress_total"]) == (
        "Scene 2/3",
        2,
        3,
    )


def test_finished_jobs_are_untouched(settings):
    init_db(settings)
    job_id = job_service.create_job(settings, None, "story_generate", "Queued")
    job_service.update_job(settings, job_id, status="completed", result='{"ok": true}')

    create_app(settings)

    job = job_service.get_job(settings, job_id)
    assert job["status"] == "completed"
    assert job["result"] == {"ok": True}
