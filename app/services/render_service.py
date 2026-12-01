"""Final render: assemble the film, verify it and report through the job.

The router creates the job and this module is its body, so production can render
without importing the exports router.
"""

from __future__ import annotations

from ..config import Settings
from ..models.project import Project
from . import assembly_service, job_service, media_service, production_service, story_service


def run_render(
    settings: Settings,
    project: Project,
    job_id: str,
    transition: str = "cut",
    transition_sec: float | None = None,
    partial: bool = False,
) -> dict:
    document = story_service.current_document(settings, project)
    if document is None:
        raise assembly_service.AssemblyError("Generate a story first.")
    media_service.forward_stage(settings, project, "RENDERING")

    state = {"done": 0, "total": 0}

    def progress(message: str, done: int = 0, total: int = 0) -> None:
        if total:
            state["done"], state["total"] = done, total
        job_service.update_job(settings, job_id, message=message)
        job_service.set_progress(
            settings, message, state["done"], state["total"], job_id=job_id
        )

    outcome = assembly_service.render(
        settings,
        project,
        document,
        progress=progress,
        transition=transition,
        transition_sec=transition_sec,
    )
    # Verify the file we just wrote, and keep the result with the export.
    verification = production_service.verify_export(settings, project, outcome)
    media_service.update_options(
        settings,
        project.id,
        outcome["asset_id"],
        {"verification": verification, "partial": partial},
    )
    outcome["verification"] = verification
    outcome["partial"] = partial
    job_service.update_job(
        settings,
        job_id,
        message=(
            "Export verified " if verification["ok"] else "Export written, verification failed "
        )
        + f"({verification.get('duration_sec')}s)",
    )
    return outcome
