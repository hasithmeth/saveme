"""Application factory: lifespan, error handling, routes, static files."""

from __future__ import annotations

import importlib.resources
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from . import __version__
from .api import router as api_router
from .config import ConfigState, build_config, validate_download_dir
from .errors import SaveMeError, sanitize_message
from .middleware import LocalOriginMiddleware
from .system import detect_ffmpeg

log = logging.getLogger(__name__)


class NoCacheStaticFiles(StaticFiles):
    """Static assets change on every edit; a cached app.js wastes an afternoon."""

    def file_response(self, *args, **kwargs):  # type: ignore[override]
        response = super().file_response(*args, **kwargs)
        response.headers["Cache-Control"] = "no-cache"
        return response


def _configure_logging(level: str) -> None:
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)-8s %(name)s: %(message)s",
    )


def create_app(config: ConfigState | None = None) -> FastAPI:
    state = config or build_config()
    settings = state.settings
    _configure_logging(settings.log_level)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        # Import here so the module graph stays acyclic and tests can patch.
        from .jobs import JobManager

        settings = app.state.config.settings

        resolved = validate_download_dir(settings.download_dir, root=settings.download_root)
        settings.download_dir = resolved
        settings.temp_dir.mkdir(parents=True, exist_ok=True)
        log.info("downloads -> %s", resolved)

        app.state.ffmpeg = detect_ffmpeg(settings)
        if not app.state.ffmpeg.available:
            log.warning(
                "ffmpeg not found. Video quality will be limited to pre-merged "
                "formats and audio presets are unavailable. Install it with: %s",
                app.state.ffmpeg.install_hint,
            )
        elif not app.state.ffmpeg.has_ffprobe:
            log.warning("ffprobe not found; some format detection may be degraded.")

        if not settings.is_loopback:
            log.warning(
                "Listening on %s, not loopback. saveme has NO authentication and "
                "writes files to disk — do not expose it to an untrusted network.",
                settings.host,
            )

        manager = JobManager(settings=settings, ffmpeg=app.state.ffmpeg)
        app.state.jobs = manager
        await manager.start()
        try:
            yield
        finally:
            await manager.shutdown()

    app = FastAPI(
        title="saveme",
        version=__version__,
        description="Local-first video downloader built on yt-dlp.",
        lifespan=lifespan,
    )
    app.state.config = state

    app.add_middleware(LocalOriginMiddleware, settings=settings)

    @app.exception_handler(SaveMeError)
    async def _handle_saveme_error(request: Request, exc: SaveMeError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content={
                "code": exc.code,
                "message": sanitize_message(exc.message),
                "detail": sanitize_message(exc.detail) if exc.detail else None,
            },
        )

    app.include_router(api_router, prefix="/api")

    # Mounted last: the API router must win for /api/*.
    static_dir = importlib.resources.files("saveme") / "static"
    app.mount("/", NoCacheStaticFiles(directory=str(static_dir), html=True), name="static")

    return app


app = create_app()
