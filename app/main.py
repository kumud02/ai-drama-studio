"""FastAPI application entry point.

Start with:  .venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
or simply:   ./scripts/start.sh
"""

from __future__ import annotations

from pathlib import Path
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from .config import APP_NAME, APP_VERSION, Settings
from .database import init_db
from .routers import (
    audio,
    dialogue,
    exports,
    flow,
    generation_settings,
    images,
    jobs,
    lipsync,
    media,
    models,
    preview,
    production,
    projects,
    stories,
    system,
)
from .services import job_service

LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost"})


def _same_origin(origin: str, request: Request) -> bool:
    """True only for this exact scheme://host:port, never for ``null``."""
    try:
        parsed = urlsplit(origin)
        return (
            parsed.scheme == request.url.scheme
            and parsed.hostname in LOOPBACK_HOSTS
            and parsed.netloc.lower() == request.url.netloc.lower()
        )
    except ValueError:
        return False


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings.from_env()
    settings.ensure_dirs()
    init_db(settings)
    # Nothing in memory survives a restart, so jobs left running are dead.
    job_service.recover_stale_jobs(settings)

    app = FastAPI(title=APP_NAME, version=APP_VERSION)
    app.state.settings = settings

    app.include_router(system.router, prefix="/api")
    app.include_router(projects.router, prefix="/api")
    app.include_router(stories.router, prefix="/api")
    app.include_router(media.assets_router, prefix="/api")
    app.include_router(models.router, prefix="/api")
    app.include_router(images.router, prefix="/api")
    app.include_router(media.files_router)
    app.include_router(audio.router, prefix="/api")
    app.include_router(dialogue.router, prefix="/api")
    app.include_router(exports.router, prefix="/api")
    app.include_router(flow.router, prefix="/api")
    app.include_router(generation_settings.router, prefix="/api")
    app.include_router(preview.router, prefix="/api")
    app.include_router(production.router, prefix="/api")
    app.include_router(lipsync.router, prefix="/api")
    app.include_router(jobs.router, prefix="/api")
    app.mount("/static", StaticFiles(directory=str(settings.static_dir)), name="static")

    @app.middleware("http")
    async def loopback_only(request: Request, call_next):
        """No auth: only this machine's own pages may drive the app.

        The Host check stops DNS rebinding (a foreign domain pointed at
        127.0.0.1), and the Origin check stops a page on another site from
        posting to the loopback port. Requests without Origin (curl, the
        start script's health check) still pass.
        """
        if request.url.hostname not in LOOPBACK_HOSTS:
            return JSONResponse(
                status_code=403, content={"detail": "Only loopback hosts are allowed"}
            )
        origin = request.headers.get("origin")
        if origin is not None and not _same_origin(origin, request):
            return JSONResponse(
                status_code=403,
                content={"detail": "Cross-origin requests are not allowed"},
            )
        return await call_next(request)

    @app.middleware("http")
    async def no_static_cache(request: Request, call_next):
        """Local app: always re-read JS/CSS so an edit is visible on reload."""
        response = await call_next(request)
        if request.url.path.startswith("/static/"):
            response.headers["Cache-Control"] = "no-store, max-age=0"
        return response

    @app.get("/", include_in_schema=False)
    def dashboard() -> FileResponse:
        return FileResponse(Path(settings.templates_dir) / "index.html")

    @app.exception_handler(Exception)
    async def internal_error(request: Request, exc: Exception):
        """Unhandled errors get the same sanitised body, never a traceback."""
        return JSONResponse(status_code=500, content={"detail": "Internal server error"})

    return app


app = create_app()
