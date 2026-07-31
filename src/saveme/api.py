"""HTTP routes. Everything lives under /api."""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request, Response, WebSocket, WebSocketDisconnect

from . import __version__
from .config import (
    RUNTIME_EDITABLE,
    ConfigState,
    Settings,
    describe_path,
    load_overlay,
    save_overlay,
    validate_download_dir,
)
from .errors import ConfigError, JobConflictError, ServerControlError
from .extractor import Extractor
from .filenames import is_case_only_change, sanitize_stem, target_for
from .formats import PRESET_LABELS, requires_ffmpeg
from .jobs import TERMINAL, JobManager, JobStatus
from .models import (
    ClearedResponse,
    ConfigResponse,
    ConfigUpdate,
    ConfigValue,
    DownloadRequest,
    EnqueueResponse,
    ExtractRequest,
    ExtractResponse,
    HealthResponse,
    JobListResponse,
    JobView,
    PathCheckRequest,
    PathCheckResponse,
    PresetOption,
    QuitResponse,
    RenameRequest,
)
from .system import FFmpegInfo, detect_ffmpeg, ytdlp_version

log = logging.getLogger(__name__)

router = APIRouter()


# --------------------------------------------------------------------------
# Dependencies
# --------------------------------------------------------------------------


def get_state(request: Request) -> ConfigState:
    return request.app.state.config


def get_settings_dep(state: Annotated[ConfigState, Depends(get_state)]) -> Settings:
    return state.settings


def get_ffmpeg(request: Request) -> FFmpegInfo:
    return request.app.state.ffmpeg


def get_jobs(request: Request) -> JobManager:
    return request.app.state.jobs


def get_extractor(request: Request) -> Extractor:
    extractor = getattr(request.app.state, "extractor", None)
    if extractor is None:
        extractor = Extractor(request.app.state.config.settings, request.app.state.ffmpeg)
        request.app.state.extractor = extractor
    return extractor


StateDep = Annotated[ConfigState, Depends(get_state)]
SettingsDep = Annotated[Settings, Depends(get_settings_dep)]
FFmpegDep = Annotated[FFmpegInfo, Depends(get_ffmpeg)]
JobsDep = Annotated[JobManager, Depends(get_jobs)]
ExtractorDep = Annotated[Extractor, Depends(get_extractor)]


# --------------------------------------------------------------------------
# Health
# --------------------------------------------------------------------------


@router.get("/health", response_model=HealthResponse)
async def health(
    request: Request,
    settings: SettingsDep,
    jobs: JobsDep,
    refresh: Annotated[bool, Query()] = False,
) -> HealthResponse:
    if refresh:
        request.app.state.ffmpeg = detect_ffmpeg(settings)
        request.app.state.extractor = None
    ffmpeg = request.app.state.ffmpeg

    writable = os.access(settings.download_dir, os.W_OK) and settings.download_dir.is_dir()
    degraded = not ffmpeg.available or not writable

    return HealthResponse(
        status="degraded" if degraded else "ok",
        version=__version__,
        ytdlp_version=ytdlp_version(),
        ffmpeg=ffmpeg.as_dict(),  # type: ignore[arg-type]
        download_dir=str(settings.download_dir),
        download_dir_writable=writable,
        active_jobs=jobs.active_count,
        can_quit=request.app.state.clients.can_quit,
    )


# --------------------------------------------------------------------------
# Lifecycle
# --------------------------------------------------------------------------


@router.websocket("/ws")
async def ui_socket(websocket: WebSocket) -> None:
    """Liveness only -- no messages, in either direction.

    The socket exists so the server can tell "the window is open" from "the
    window is gone", which no amount of request polling can answer: app.js
    stops issuing requests entirely while the tab is hidden.
    """
    policy = websocket.app.state.origin_policy
    headers = websocket.headers
    # Middleware never runs for a socket, and WebSockets are exempt from the
    # same-origin policy, so any page the user visits could otherwise hold this
    # open and keep the app alive indefinitely.
    if not policy.host_allowed(headers.get("host")) or not policy.origin_allowed(
        headers.get("origin")
    ):
        await websocket.close(code=1008)
        return

    clients = websocket.app.state.clients
    await websocket.accept()
    clients.connect()
    try:
        # receive_text() is how we wait for the peer to go away. The client
        # never sends anything, so this blocks until the socket closes.
        while True:
            await websocket.receive_text()
    except WebSocketDisconnect:
        pass
    finally:
        clients.disconnect()


@router.post("/quit", response_model=QuitResponse)
async def quit_server(request: Request) -> QuitResponse:
    """Stop the server on request from the UI.

    The frozen build has no console, so without this the only deliberate way
    to stop saveme is Task Manager.
    """
    clients = request.app.state.clients
    if not clients.quit():
        raise ServerControlError(
            "This server was started by something else, so saveme cannot stop "
            "it. Stop it where you started it (Ctrl-C)."
        )
    return QuitResponse(stopping=True)


# --------------------------------------------------------------------------
# Extraction
# --------------------------------------------------------------------------


@router.post("/extract", response_model=ExtractResponse)
async def extract(payload: ExtractRequest, extractor: ExtractorDep) -> ExtractResponse:
    return await extractor.extract(payload.url, force_playlist=payload.force_playlist)


# --------------------------------------------------------------------------
# Downloads
# --------------------------------------------------------------------------


@router.post("/download", response_model=EnqueueResponse, status_code=202)
async def enqueue(
    payload: DownloadRequest, settings: SettingsDep, jobs: JobsDep
) -> EnqueueResponse:
    from .extractor import validate_url

    items = [
        item.model_copy(update={"url": validate_url(item.url, settings)})
        for item in payload.items
    ]
    preset = payload.preset or settings.default_preset
    views, batch_id = jobs.enqueue(
        items, preset=preset, playlist_title=payload.playlist_title
    )
    return EnqueueResponse(jobs=views, batch_id=batch_id)


@router.get("/jobs", response_model=JobListResponse)
async def list_jobs(
    jobs: JobsDep,
    status: Annotated[list[str] | None, Query()] = None,
    batch_id: Annotated[str | None, Query()] = None,
    since_version: Annotated[int | None, Query(ge=0)] = None,
) -> JobListResponse:
    views, max_version, active, total = jobs.list_jobs(
        statuses=set(status) if status else None,
        batch_id=batch_id,
        since_version=since_version,
    )
    return JobListResponse(
        jobs=views, max_version=max_version, active_count=active, total_count=total
    )


@router.get("/jobs/{job_id}", response_model=JobView)
async def get_job(job_id: str, jobs: JobsDep) -> JobView:
    return jobs.get_job(job_id).to_view()


@router.post("/jobs/{job_id}/cancel", response_model=JobView, status_code=202)
async def cancel_job(job_id: str, jobs: JobsDep) -> JobView:
    return jobs.cancel(job_id)


@router.post("/jobs/{job_id}/rename", response_model=JobView)
async def rename_job(
    job_id: str, payload: RenameRequest, jobs: JobsDep, settings: SettingsDep
) -> JobView:
    """Set the name the finished file should have.

    While a job is running there is no stable file to move yet — the download
    is still writing per-stream `.part` files — so the name is recorded and
    applied by the downloader once the file exists. On an already-completed job
    the file is renamed on disk right here.
    """
    job = jobs.get_job(job_id)

    if job.status in {JobStatus.FAILED, JobStatus.CANCELLED}:
        raise JobConflictError(f"Job is {job.status.value}; there is no file to rename.")

    if not job.is_terminal or not job.output_path:
        # Validate now so a bad name is rejected while the user is looking at
        # it, rather than being silently dropped at completion.
        sanitize_stem(payload.filename)
        return jobs.rename(job_id, desired_filename=payload.filename)

    current = Path(job.output_path)
    target = target_for(current, payload.filename)

    resolved = target.resolve()
    if not resolved.is_relative_to(settings.download_dir.resolve()):
        raise ConfigError(
            "That name would put the file outside the download directory.",
            code="path_escape",
            status_code=403,
        )

    if not current.exists():
        raise JobConflictError("The downloaded file is no longer where it was saved.")

    if resolved.exists() and not is_case_only_change(current.resolve(), resolved):
        raise JobConflictError(f"{resolved.name} already exists in that folder.")

    # Filesystem work happens outside the manager lock on purpose: `update()`
    # is documented as no-I/O because it runs on every progress tick.
    try:
        os.replace(current, resolved)
    except OSError as exc:
        raise JobConflictError(f"Could not rename the file: {exc.strerror or exc}") from exc

    return jobs.rename(
        job_id,
        desired_filename=payload.filename,
        filename=resolved.name,
        output_path=str(resolved),
    )


@router.delete("/jobs/{job_id}", status_code=204)
async def delete_job(job_id: str, jobs: JobsDep) -> Response:
    jobs.remove(job_id)
    return Response(status_code=204)


@router.post("/jobs/clear-completed", response_model=ClearedResponse)
async def clear_completed(jobs: JobsDep) -> ClearedResponse:
    return ClearedResponse(removed=jobs.clear_completed())


# --------------------------------------------------------------------------
# Config
# --------------------------------------------------------------------------


def _config_response(state: ConfigState, ffmpeg: FFmpegInfo) -> ConfigResponse:
    settings = state.settings
    return ConfigResponse(
        download_dir=ConfigValue(
            value=str(settings.download_dir),
            source=state.source_of("download_dir"),
            editable=settings.allow_runtime_config,
        ),
        default_preset=ConfigValue(
            value=settings.default_preset.value,
            source=state.source_of("default_preset"),
            editable=settings.allow_runtime_config,
        ),
        max_concurrent_downloads=ConfigValue(
            value=settings.max_concurrent_downloads,
            source="env",
            editable=False,
        ),
        download_root=str(settings.download_root),
        presets=[
            PresetOption(
                value=preset,
                label=label,
                requires_ffmpeg=requires_ffmpeg(preset),
            )
            for preset, label in PRESET_LABELS.items()
        ],
        allow_runtime_config=settings.allow_runtime_config,
    )


@router.get("/config", response_model=ConfigResponse)
async def get_config(state: StateDep, ffmpeg: FFmpegDep) -> ConfigResponse:
    return _config_response(state, ffmpeg)


@router.put("/config", response_model=ConfigResponse)
async def update_config(
    payload: ConfigUpdate, request: Request, state: StateDep, ffmpeg: FFmpegDep, jobs: JobsDep
) -> ConfigResponse:
    settings = state.settings
    if not settings.allow_runtime_config:
        raise ConfigError(
            "Runtime configuration is disabled (SAVEME_ALLOW_RUNTIME_CONFIG=false).",
            code="runtime_config_disabled",
            status_code=403,
        )

    overlay = load_overlay(settings.runtime_config_path)

    for field in payload.reset or []:
        if field not in RUNTIME_EDITABLE:
            raise ConfigError(f"{field!r} is not a runtime-editable setting.", code="not_editable")
        overlay.pop(field, None)
        # Restore the pre-overlay value, not the class default: with a custom
        # SAVEME_DOWNLOAD_ROOT the built-in ~/Downloads/saveme is outside the
        # jail, so resetting to it would fail with a confusing 403.
        if field == "download_dir":
            resolved = validate_download_dir(
                state.baseline.download_dir, root=settings.download_root
            )
            settings.download_dir = resolved
        elif field == "default_preset":
            settings.default_preset = state.baseline.default_preset
        state.sources[field] = state.baseline_source(field)

    if payload.download_dir is not None:
        if jobs.active_count:
            # Running jobs already hold the old path; a split outcome is more
            # surprising than a refusal.
            raise JobConflictError(
                "Finish or cancel the active downloads before changing the download directory."
            )
        resolved = validate_download_dir(payload.download_dir, root=settings.download_root)
        settings.download_dir = resolved
        overlay["download_dir"] = str(resolved)
        state.sources["download_dir"] = "runtime"

    if payload.default_preset is not None:
        settings.default_preset = payload.default_preset
        overlay["default_preset"] = payload.default_preset.value
        state.sources["default_preset"] = "runtime"

    save_overlay(settings.runtime_config_path, overlay)
    # The extractor and download runner captured the old settings object; it is
    # mutated in place above, but drop the cached extractor to be explicit.
    request.app.state.extractor = None
    return _config_response(state, ffmpeg)


@router.post("/config/validate-path", response_model=PathCheckResponse)
async def validate_path(payload: PathCheckRequest, settings: SettingsDep) -> PathCheckResponse:
    return PathCheckResponse(**describe_path(payload.path, root=settings.download_root))


__all__ = ["router", "TERMINAL"]
