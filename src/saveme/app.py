"""Application factory: lifespan, error handling, routes, static files."""

from __future__ import annotations

import logging
import mimetypes
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from logging.handlers import RotatingFileHandler
from typing import TYPE_CHECKING

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from . import __version__
from .api import router as api_router
from .config import ConfigState, build_config, validate_download_dir
from .errors import SaveMeError, sanitize_message
from .lifecycle import ClientRegistry
from .middleware import LocalOriginMiddleware, LocalOriginPolicy
from .resources import log_file, static_dir
from .system import detect_ffmpeg

log = logging.getLogger(__name__)


class NoCacheStaticFiles(StaticFiles):
    """Static assets change on every edit; a cached app.js wastes an afternoon."""

    def file_response(self, *args, **kwargs):  # type: ignore[override]
        response = super().file_response(*args, **kwargs)
        response.headers["Cache-Control"] = "no-cache"
        return response


def _pin_mime_types() -> None:
    """Don't let the OS decide what a .js file is.

    Windows resolves MIME types from the registry, where any third-party
    installer can leave `.js` mapped to `text/plain`. index.html loads app.js
    with `type="module"`, and browsers refuse a module served with a non-JS
    type — so the page comes up blank with a console error and nothing at all
    in the server log.
    """
    mimetypes.add_type("text/javascript", ".js")
    mimetypes.add_type("text/css", ".css")


def _configure_logging(level: str) -> None:
    handlers: list[logging.Handler] = []
    if sys.stderr is not None:
        handlers.append(logging.StreamHandler(sys.stderr))

    # A packaged build may have no console at all, so the file is the only
    # place a user can find out why the window closed.
    if (path := log_file()) is not None:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            handlers.append(
                RotatingFileHandler(path, maxBytes=1_000_000, backupCount=2, encoding="utf-8")
            )
        except OSError as exc:  # a read-only home must not stop the server
            print(f"saveme: cannot write log to {path}: {exc}", file=sys.stderr)

    if not handlers:
        handlers.append(logging.NullHandler())

    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)-8s %(name)s: %(message)s",
        handlers=handlers,
        # create_app legitimately runs more than once (tests, and
        # `uvicorn saveme.app:app`); basicConfig is otherwise a silent no-op
        # after the first call.
        force=True,
    )


def create_app(config: ConfigState | None = None) -> FastAPI:
    state = config or build_config()
    settings = state.settings
    _configure_logging(settings.log_level)
    _pin_mime_types()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        # Import here so the module graph stays acyclic and tests can patch.
        from .jobs import JobManager

        settings = app.state.config.settings

        resolved = validate_download_dir(settings.download_dir, root=settings.download_root)
        settings.download_dir = resolved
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

        clients = ClientRegistry(
            grace_seconds=settings.idle_exit_grace_seconds,
            # Closing the window mid-download finishes the download. Anything
            # else throws away work the user asked for.
            is_busy=lambda: manager.active_count > 0,
            request_exit=app.state.request_shutdown,
            enabled=settings.exit_when_idle,
        )
        app.state.clients = clients
        await clients.start()
        try:
            yield
        finally:
            await clients.stop()
            await manager.shutdown()

    app = FastAPI(
        title="saveme",
        version=__version__,
        description="Local-first video downloader built on yt-dlp.",
        lifespan=lifespan,
    )
    app.state.config = state
    # Filled in by cli.main, which owns the uvicorn Server and is therefore the
    # only place that can actually stop it. Stays None under an externally
    # managed server (`uvicorn saveme.app:app`), where quitting is not ours to
    # do; /api/health reports that so the UI can hide the Quit button.
    app.state.request_shutdown = None
    # The WebSocket route has to run the Host/Origin checks itself; middleware
    # never sees a socket. See LocalOriginPolicy.
    app.state.origin_policy = LocalOriginPolicy(settings)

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
    directory = static_dir()
    if not directory.is_dir():
        # StaticFiles would raise here anyway, but with a message that sends a
        # packaged user looking in the wrong place entirely.
        raise RuntimeError(
            f"Web UI assets are missing at {directory}. In a packaged build this "
            "means the archive was extracted incompletely — unpack the download again."
        )
    app.mount("/", NoCacheStaticFiles(directory=str(directory), html=True), name="static")

    return app


_app: FastAPI | None = None

if TYPE_CHECKING:  # `app` is produced by __getattr__ below; declare it for tooling
    app: FastAPI


def __getattr__(name: str) -> object:
    """Build the module-level `app` on first access, not at import time.

    `uvicorn saveme.app:app` needs the attribute to exist, but building it
    eagerly meant every import of this module — including from `cli.main`,
    which then builds a second one — ran config loading and static-path
    resolution as a side effect. In a frozen build a failure there happens
    before any error handling exists, so the window just closes with nothing
    written anywhere. PEP 562 keeps the attribute without the cost.
    """
    if name == "app":
        global _app
        if _app is None:
            _app = create_app()
        return _app
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = ["NoCacheStaticFiles", "app", "create_app"]
