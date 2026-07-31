"""Pydantic request/response models — the API contract."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, Field

from .formats import FormatPreset

# --------------------------------------------------------------------------
# Extraction
# --------------------------------------------------------------------------


class FormatSummary(BaseModel):
    format_id: str
    ext: str | None = None
    resolution: str | None = None
    fps: float | None = None
    vcodec: str | None = None
    acodec: str | None = None
    filesize: int | None = None
    filesize_approx: int | None = None
    tbr: float | None = None


class VideoInfo(BaseModel):
    id: str
    title: str
    url: str | None = None
    uploader: str | None = None
    duration: float | None = None
    duration_string: str | None = None
    thumbnail: str | None = None
    extractor: str | None = None
    live_status: str | None = None
    is_flat: bool = False
    playlist_index: int | None = None
    formats: list[FormatSummary] | None = None


class PlaylistInfo(BaseModel):
    id: str
    title: str
    uploader: str | None = None
    entry_count: int
    truncated: bool = False
    entries: list[VideoInfo] = Field(default_factory=list)


class ExtractRequest(BaseModel):
    url: str
    force_playlist: bool = False


class ExtractResponse(BaseModel):
    kind: Literal["video", "playlist"]
    video: VideoInfo | None = None
    playlist: PlaylistInfo | None = None
    elapsed_ms: int = 0


# --------------------------------------------------------------------------
# Jobs
# --------------------------------------------------------------------------

JobStatusLiteral = Literal[
    "pending",
    "extracting",
    "downloading",
    "postprocessing",
    "completed",
    "failed",
    "cancelled",
]


class JobView(BaseModel):
    """A point-in-time copy of a Job.

    Always a copy — never the live object, or FastAPI would serialize a struct
    a worker thread is concurrently mutating and produce torn reads.
    """

    id: str
    url: str
    title: str | None = None
    preset: FormatPreset
    status: JobStatusLiteral
    percent: float = 0.0
    downloaded_bytes: int = 0
    total_bytes: int | None = None
    total_is_estimate: bool = False
    speed: float | None = None
    eta: int | None = None
    phase: str | None = None
    filename: str | None = None
    desired_filename: str | None = None
    output_path: str | None = None
    error: str | None = None
    error_code: str | None = None
    warnings: list[str] = Field(default_factory=list)
    postprocessor: str | None = None
    batch_id: str | None = None
    playlist_index: int | None = None
    cancelling: bool = False
    created_at: datetime
    started_at: datetime | None = None
    finished_at: datetime | None = None
    version: int = 0


class DownloadItem(BaseModel):
    url: str
    title: str | None = Field(
        default=None, description="Shown on the job immediately, before extraction resolves."
    )
    playlist_index: int | None = Field(
        default=None,
        ge=1,
        description=(
            "1-based position within the playlist. Required to disambiguate "
            "entries that share a URL — many extractors report the containing "
            "page as the URL of every entry, so without an index each job would "
            "download the whole page again."
        ),
    )


class DownloadRequest(BaseModel):
    items: Annotated[list[DownloadItem], Field(min_length=1, max_length=500)]
    preset: FormatPreset | None = None
    playlist_title: str | None = None


class RenameRequest(BaseModel):
    filename: str = Field(
        description=(
            "New name without a path. The extension is kept from the existing "
            "file and never taken from here."
        ),
    )


class EnqueueResponse(BaseModel):
    jobs: list[JobView]
    batch_id: str | None = None


class JobListResponse(BaseModel):
    jobs: list[JobView]
    max_version: int = 0
    active_count: int = 0
    total_count: int = 0


class ClearedResponse(BaseModel):
    removed: int


# --------------------------------------------------------------------------
# Config / health
# --------------------------------------------------------------------------


class ConfigValue(BaseModel):
    value: Any
    source: Literal["runtime", "env", "default"]
    editable: bool


class PresetOption(BaseModel):
    value: FormatPreset
    label: str
    requires_ffmpeg: bool


class ConfigResponse(BaseModel):
    download_dir: ConfigValue
    default_preset: ConfigValue
    max_concurrent_downloads: ConfigValue
    download_root: str
    presets: list[PresetOption]
    allow_runtime_config: bool


class ConfigUpdate(BaseModel):
    download_dir: str | None = None
    default_preset: FormatPreset | None = None
    reset: list[str] | None = Field(
        default=None, description="Field names to drop from the runtime overlay."
    )


class PathCheckRequest(BaseModel):
    path: str


class PathCheckResponse(BaseModel):
    valid: bool
    resolved: str | None = None
    exists: bool = False
    will_create: bool = False
    error: str | None = None
    code: str | None = None
    expanded_from: str | None = None


class FFmpegView(BaseModel):
    available: bool
    path: str | None = None
    version: str | None = None
    source: str
    has_ffprobe: bool = False
    install_hint: str


class HealthResponse(BaseModel):
    status: Literal["ok", "degraded"]
    version: str
    ytdlp_version: str
    ffmpeg: FFmpegView
    download_dir: str
    download_dir_writable: bool
    active_jobs: int = 0
    # False when saveme does not own the server process (`uvicorn saveme.app:app`),
    # so the UI can hide a Quit button that could not work.
    can_quit: bool = False


class QuitResponse(BaseModel):
    stopping: bool


class ErrorResponse(BaseModel):
    code: str
    message: str
    detail: str | None = None
