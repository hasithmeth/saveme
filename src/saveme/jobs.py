"""Job tracking and the download worker pool."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import threading
import uuid
from collections.abc import Callable, Iterable
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from .config import Settings
from .errors import FFmpegRequiredError, JobConflictError, JobNotFoundError
from .formats import FormatPreset, requires_ffmpeg
from .models import DownloadItem, JobView
from .system import FFmpegInfo

log = logging.getLogger(__name__)

PRUNE_INTERVAL_SECONDS = 600


class JobStatus(StrEnum):
    PENDING = "pending"
    EXTRACTING = "extracting"
    DOWNLOADING = "downloading"
    POSTPROCESSING = "postprocessing"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


TERMINAL: frozenset[JobStatus] = frozenset(
    {JobStatus.COMPLETED, JobStatus.FAILED, JobStatus.CANCELLED}
)


def _now() -> datetime:
    return datetime.now(UTC)


@dataclass
class Job:
    id: str
    url: str
    preset: FormatPreset
    title: str | None = None
    status: JobStatus = JobStatus.PENDING
    percent: float = 0.0
    downloaded_bytes: int = 0
    total_bytes: int | None = None
    total_is_estimate: bool = False
    speed: float | None = None
    eta: int | None = None
    phase: str | None = None
    filename: str | None = None
    # What the *user* asked the finished file to be called. Deliberately not a
    # reuse of `filename`: the progress hook overwrites that every tick with a
    # transient per-stream basename, and _cleanup_partials globs on it, so
    # overwriting it would make a later cancel leak .part files.
    desired_filename: str | None = None
    output_path: str | None = None
    error: str | None = None
    error_code: str | None = None
    warnings: list[str] = field(default_factory=list)
    postprocessor: str | None = None
    batch_id: str | None = None
    playlist_title: str | None = None
    playlist_index: int | None = None
    created_at: datetime = field(default_factory=_now)
    started_at: datetime | None = None
    finished_at: datetime | None = None
    version: int = 0
    cancel_event: threading.Event = field(default_factory=threading.Event)

    @property
    def is_terminal(self) -> bool:
        return self.status in TERMINAL

    def to_view(self) -> JobView:
        return JobView(
            id=self.id,
            url=self.url,
            title=self.title,
            preset=self.preset,
            status=self.status.value,
            percent=round(self.percent, 2),
            downloaded_bytes=self.downloaded_bytes,
            total_bytes=self.total_bytes,
            total_is_estimate=self.total_is_estimate,
            speed=self.speed,
            eta=self.eta,
            phase=self.phase,
            filename=self.filename,
            desired_filename=self.desired_filename,
            output_path=self.output_path,
            error=self.error,
            error_code=self.error_code,
            warnings=list(self.warnings),
            postprocessor=self.postprocessor,
            batch_id=self.batch_id,
            playlist_index=self.playlist_index,
            cancelling=self.cancel_event.is_set() and not self.is_terminal,
            created_at=self.created_at,
            started_at=self.started_at,
            finished_at=self.finished_at,
            version=self.version,
        )


Runner = Callable[[Job, "JobManager"], None]


class JobManager:
    """Lock-protected job state plus a dedicated download thread pool.

    The pool is *separate* from asyncio's default executor on purpose: a
    long-running download must never occupy a thread that metadata extraction
    (`asyncio.to_thread`) also draws from, or N concurrent downloads would stall
    every other threaded call in the process.
    """

    def __init__(
        self,
        settings: Settings,
        ffmpeg: FFmpegInfo | None = None,
        runner: Runner | None = None,
    ) -> None:
        self.settings = settings
        self.ffmpeg = ffmpeg
        self._jobs: dict[str, Job] = {}
        self._lock = threading.RLock()
        self._futures: dict[str, Future] = {}
        # One monotonic counter for all jobs, not a per-job one. `version` is
        # the delta-poll cursor: with per-job counters a newly created job would
        # start at 0 and never satisfy `version > since_version`, so the UI
        # would never see jobs queued after its first poll.
        self._version = 0
        self._pool = ThreadPoolExecutor(
            max_workers=settings.max_concurrent_downloads,
            thread_name_prefix="saveme-dl",
        )
        self._pruner: asyncio.Task | None = None
        self._runner: Runner
        if runner is not None:
            self._runner = runner
        else:
            from .downloader import DownloadRunner

            self._runner = DownloadRunner(settings, ffmpeg)

    # -- lifecycle ---------------------------------------------------------

    async def start(self) -> None:
        self._pruner = asyncio.create_task(self._prune_loop())

    async def shutdown(self) -> None:
        if self._pruner is not None:
            self._pruner.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._pruner
            self._pruner = None

        with self._lock:
            for job in self._jobs.values():
                if not job.is_terminal:
                    job.cancel_event.set()

        self._pool.shutdown(wait=False, cancel_futures=True)
        # Bounded join so Ctrl-C does not hang behind an in-flight download.
        try:
            await asyncio.wait_for(asyncio.to_thread(self._pool.shutdown, True), timeout=10)
        except TimeoutError:
            log.warning("download workers did not stop within 10s; exiting anyway")

    async def _prune_loop(self) -> None:
        while True:
            try:
                await asyncio.sleep(PRUNE_INTERVAL_SECONDS)
                removed = self.prune()
                if removed:
                    log.debug("pruned %d finished job(s)", removed)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 # pragma: no cover
                log.exception("job pruner failed")

    def prune(self) -> int:
        cutoff = _now().timestamp() - self.settings.job_retention_hours * 3600
        with self._lock:
            stale = [
                job_id
                for job_id, job in self._jobs.items()
                if job.is_terminal
                and (job.finished_at or job.created_at).timestamp() < cutoff
            ]
            for job_id in stale:
                self._jobs.pop(job_id, None)
                self._futures.pop(job_id, None)
        return len(stale)

    # -- mutation ----------------------------------------------------------

    def _bump(self, job: Job) -> None:
        """Caller must hold the lock."""
        self._version += 1
        job.version = self._version

    def update(self, job_id: str, **fields: Any) -> None:
        """Called from worker threads on every progress tick.

        Keep this body to plain attribute assignment — no logging, no
        formatting, no I/O. yt-dlp fires progress hooks per chunk.
        """
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None or job.is_terminal:
                return
            for key, value in fields.items():
                setattr(job, key, value)
            self._bump(job)

    def finish(
        self,
        job_id: str,
        status: JobStatus,
        *,
        error: str | None = None,
        error_code: str | None = None,
        output_path: str | None = None,
    ) -> None:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None or job.is_terminal:
                return
            job.status = status
            job.error = error
            job.error_code = error_code
            job.finished_at = _now()
            job.speed = None
            job.eta = None
            job.postprocessor = None
            if output_path:
                job.output_path = output_path
            if status is JobStatus.COMPLETED:
                job.percent = 100.0
            self._bump(job)

    def add_warning(self, job_id: str, message: str) -> None:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None or message in job.warnings:
                return
            job.warnings.append(message)
            self._bump(job)

    # -- queueing ----------------------------------------------------------

    def enqueue(
        self,
        items: Iterable[DownloadItem],
        *,
        preset: FormatPreset,
        playlist_title: str | None = None,
    ) -> tuple[list[JobView], str | None]:
        item_list = list(items)
        if requires_ffmpeg(preset) and not (self.ffmpeg and self.ffmpeg.available):
            hint = self.ffmpeg.install_hint if self.ffmpeg else "install ffmpeg"
            raise FFmpegRequiredError(
                f"The {preset.value} preset needs ffmpeg to convert audio. Install it: {hint}",
            )

        batch_id = uuid.uuid4().hex[:12] if len(item_list) > 1 else None
        views: list[JobView] = []

        video_degraded = not requires_ffmpeg(preset) and not (
            self.ffmpeg and self.ffmpeg.available
        )

        for item in item_list:
            job = Job(
                id=uuid.uuid4().hex[:12],
                url=item.url,
                preset=preset,
                title=item.title,
                batch_id=batch_id,
                playlist_title=playlist_title,
                playlist_index=item.playlist_index,
            )
            if video_degraded:
                job.warnings.append(
                    "ffmpeg not found; quality limited to pre-merged formats."
                )
            with self._lock:
                self._jobs[job.id] = job
                self._bump(job)
                views.append(job.to_view())
            # Jobs beyond max_workers sit in the executor's own queue — that
            # queue *is* the pending state, so no separate queue is needed.
            self._futures[job.id] = self._pool.submit(self._run, job)

        return views, batch_id

    def _run(self, job: Job) -> None:
        if job.cancel_event.is_set():
            self.finish(job.id, JobStatus.CANCELLED, error="Cancelled before starting.")
            return
        self.update(job.id, status=JobStatus.EXTRACTING, started_at=_now())
        try:
            self._runner(job, self)
        except Exception:  # noqa: BLE001 # pragma: no cover - runner maps its own errors
            log.exception("unhandled error in download worker for %s", job.url)
            self.finish(job.id, JobStatus.FAILED, error="Unexpected worker error.")

    # -- reads -------------------------------------------------------------

    def snapshot(self, job_id: str) -> JobView | None:
        with self._lock:
            job = self._jobs.get(job_id)
            return job.to_view() if job else None

    def snapshot_all(self) -> list[JobView]:
        """Always returns copies.

        Handing out live Job objects would let FastAPI serialize a struct a
        worker thread is mutating, producing a view whose downloaded_bytes and
        total_bytes come from different instants.
        """
        with self._lock:
            return [job.to_view() for job in self._jobs.values()]

    def list_jobs(
        self,
        *,
        statuses: set[str] | None = None,
        batch_id: str | None = None,
        since_version: int | None = None,
    ) -> tuple[list[JobView], int, int, int]:
        with self._lock:
            all_views = [job.to_view() for job in self._jobs.values()]

        with self._lock:
            max_version = self._version
        active = sum(1 for v in all_views if v.status not in {s.value for s in TERMINAL})
        total = len(all_views)

        views = all_views
        if statuses:
            views = [v for v in views if v.status in statuses]
        if batch_id:
            views = [v for v in views if v.batch_id == batch_id]
        if since_version is not None:
            views = [v for v in views if v.version > since_version]
        views.sort(key=lambda v: v.created_at)
        return views, max_version, active, total

    def get_job(self, job_id: str) -> Job:
        with self._lock:
            job = self._jobs.get(job_id)
        if job is None:
            raise JobNotFoundError(f"No job with id {job_id}.")
        return job

    def rename(
        self,
        job_id: str,
        *,
        desired_filename: str | None = None,
        filename: str | None = None,
        output_path: str | None = None,
    ) -> JobView:
        """Record a rename. Does no filesystem work — the caller does that first.

        Deliberately not routed through `update()`, which is documented as
        no-I/O *and* silently no-ops on terminal jobs — so a completed job (the
        one case where a rename actually moves a file) would quietly do nothing
        and still return 200.

        The `_bump` is what makes the change visible: the UI polls with
        `since_version`, so an unbumped job is one the client never re-fetches.
        """
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                raise JobNotFoundError(f"No job with id {job_id}.")
            if desired_filename is not None:
                job.desired_filename = desired_filename
            if filename is not None:
                job.filename = filename
            if output_path is not None:
                job.output_path = output_path
            self._bump(job)
            return job.to_view()

    # -- control -----------------------------------------------------------

    def cancel(self, job_id: str) -> JobView:
        job = self.get_job(job_id)
        with self._lock:
            if job.is_terminal:
                raise JobConflictError(f"Job is already {job.status.value}.")
            if job.status is JobStatus.POSTPROCESSING:
                # ffmpeg is already running as a subprocess; killing it mid-mux
                # leaves a corrupt file. Merges are short — be honest instead.
                raise JobConflictError(
                    "Cannot cancel during postprocessing; the merge will finish shortly."
                )
            job.cancel_event.set()
            self._bump(job)
            was_pending = job.status is JobStatus.PENDING

        future = self._futures.get(job_id)
        if was_pending and future is not None and future.cancel():
            self.finish(job_id, JobStatus.CANCELLED, error="Cancelled before starting.")

        view = self.snapshot(job_id)
        assert view is not None
        return view

    def remove(self, job_id: str) -> None:
        job = self.get_job(job_id)
        if not job.is_terminal:
            raise JobConflictError("Cancel the job before removing it.")
        with self._lock:
            self._jobs.pop(job_id, None)
            self._futures.pop(job_id, None)

    def clear_completed(self) -> int:
        with self._lock:
            done = [job_id for job_id, job in self._jobs.items() if job.is_terminal]
            for job_id in done:
                self._jobs.pop(job_id, None)
                self._futures.pop(job_id, None)
        return len(done)

    @property
    def active_count(self) -> int:
        with self._lock:
            return sum(1 for job in self._jobs.values() if not job.is_terminal)
