"""The blocking download path, executed on a worker thread."""

from __future__ import annotations

import glob
import logging
import os
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .coerce import as_int
from .config import Settings
from .errors import DownloadFailedError, SaveMeError, map_ytdlp_error, sanitize_message
from .formats import output_opts, preset_opts
from .system import FFmpegInfo
from .ytdl import base_opts

if TYPE_CHECKING:  # pragma: no cover
    from .jobs import Job, JobManager

log = logging.getLogger(__name__)


class _Cancelled(Exception):
    """Raised out of a progress hook to abort the download."""


def _phase_of(info: Any) -> str | None:
    if not isinstance(info, dict):
        return None
    vcodec = info.get("vcodec")
    acodec = info.get("acodec")
    if vcodec and vcodec != "none":
        return "video"
    if acodec and acodec != "none":
        return "audio"
    return None


class DownloadRunner:
    """Callable executed inside JobManager's thread pool."""

    def __init__(self, settings: Settings, ffmpeg: FFmpegInfo | None = None) -> None:
        self.settings = settings
        self.ffmpeg = ffmpeg

    # -- hooks -------------------------------------------------------------

    def _progress_hook(self, job: Job, manager: JobManager):
        from .jobs import JobStatus

        def hook(d: dict[str, Any]) -> None:
            if job.cancel_event.is_set():
                raise _Cancelled

            status = d.get("status")
            if status == "downloading":
                total = d.get("total_bytes")
                estimate = False
                if not total:
                    total = d.get("total_bytes_estimate")
                    estimate = bool(total)
                # Coerce here, at the boundary with yt-dlp, so `Job` only ever
                # holds the types it declares.
                total = as_int(total)
                got = as_int(d.get("downloaded_bytes")) or 0
                manager.update(
                    job.id,
                    status=JobStatus.DOWNLOADING,
                    downloaded_bytes=got,
                    total_bytes=total or None,
                    total_is_estimate=estimate,
                    percent=(got / total * 100.0) if total else 0.0,
                    speed=d.get("speed"),
                    eta=as_int(d.get("eta")),
                    phase=_phase_of(d.get("info_dict")),
                    filename=os.path.basename(d.get("filename") or d.get("tmpfilename") or ""),
                )
            elif status == "finished":
                # Fires once per *stream*, not per job: a `bv*+ba` download
                # fires it twice. Completion is when extract_info returns.
                manager.update(job.id, percent=100.0, speed=None, eta=None)
            elif status == "error":
                manager.update(job.id, speed=None, eta=None)

        return hook

    def _postprocessor_hook(self, job: Job, manager: JobManager):
        from .jobs import JobStatus

        def hook(d: dict[str, Any]) -> None:
            status = d.get("status")
            name = d.get("postprocessor") or d.get("pp") or None
            if status == "started":
                manager.update(
                    job.id, status=JobStatus.POSTPROCESSING, postprocessor=name, speed=None
                )
            elif status == "finished":
                manager.update(job.id, postprocessor=None)

        return hook

    # -- options -----------------------------------------------------------

    def build_opts(self, job: Job, manager: JobManager) -> dict[str, Any]:
        ffmpeg_ok = bool(self.ffmpeg and self.ffmpeg.available)
        download_dir = self.settings.download_dir
        in_playlist = job.playlist_index is not None or bool(job.playlist_title)

        opts = base_opts(self.settings, self.ffmpeg)
        opts.update(preset_opts(job.preset, ffmpeg_available=ffmpeg_ok))
        opts.update(output_opts(str(download_dir), in_playlist=in_playlist))
        opts.update(
            {
                "progress_hooks": [self._progress_hook(job, manager)],
                "postprocessor_hooks": [self._postprocessor_hook(job, manager)],
                "concurrent_fragment_downloads": self.settings.concurrent_fragment_downloads,
            }
        )

        if job.playlist_index is not None:
            # Select exactly one entry. Many extractors (the generic one
            # especially) report the containing page as the URL of every entry,
            # so without this each job would re-download the whole page and the
            # concurrent jobs would race on the same output files.
            opts["playlist_items"] = str(job.playlist_index)
            opts["noplaylist"] = False
        else:
            opts["noplaylist"] = True
        return opts

    # -- cleanup -----------------------------------------------------------

    PARTIAL_SUFFIXES = (".part", ".ytdl")

    def _cleanup_partials(self, job: Job) -> None:
        """Delete only this job's partial files.

        Never glob for every `.part` in the directory: concurrent jobs keep
        their own fragments right beside these.
        """
        home = self.settings.download_dir
        if not job.filename or not home.is_dir():
            return
        stem = Path(job.filename).name
        for candidate in home.rglob(f"{glob.escape(stem)}*"):
            if not candidate.is_file():
                continue
            name = candidate.name
            # ".part-Frag12" is what the fragment downloader leaves behind.
            if not name.endswith(self.PARTIAL_SUFFIXES) and ".part-" not in name:
                continue
            try:
                candidate.unlink()
            except OSError as exc:
                # Windows refuses to delete a file whose handle yt-dlp or
                # ffmpeg has not released yet. Cleanup must never fail a cancel.
                log.debug("could not remove %s: %s", candidate, exc)

    def _resolve_output(self, info: dict[str, Any]) -> str | None:
        """Find the written file.

        When a single entry is selected with `playlist_items`, yt-dlp still
        returns a playlist-shaped result and `requested_downloads` lives on the
        entry, not the top level — so descend before giving up.
        """
        candidates: list[dict[str, Any]] = [info]
        entries = info.get("entries")
        if isinstance(entries, list):
            candidates.extend(e for e in entries if isinstance(e, dict))

        for candidate in candidates:
            downloads = candidate.get("requested_downloads")
            if isinstance(downloads, list) and downloads:
                first = downloads[0]
                if isinstance(first, dict):
                    path = first.get("filepath") or first.get("_filename")
                    if path:
                        return str(path)
            path = candidate.get("filepath") or candidate.get("_filename")
            if path:
                return str(path)
        return None

    # -- entry point -------------------------------------------------------

    def __call__(self, job: Job, manager: JobManager) -> None:
        from yt_dlp import YoutubeDL

        from .jobs import JobStatus

        home = self.settings.download_dir

        try:
            opts = self.build_opts(job, manager)
        except ValueError as exc:
            manager.finish(
                job.id, JobStatus.FAILED, error=str(exc), error_code="unsupported_preset"
            )
            return

        try:
            with YoutubeDL(opts) as ydl:
                info = ydl.extract_info(job.url, download=True)
                if info is None:
                    raise DownloadFailedError("yt-dlp produced no result for this URL.")
                info = ydl.sanitize_info(info)
        except _Cancelled:
            self._cleanup_partials(job)
            manager.finish(job.id, JobStatus.CANCELLED, error="Cancelled.")
            return
        except Exception as exc:  # noqa: BLE001 - mapped below
            if _caused_by_cancel(exc):
                self._cleanup_partials(job)
                manager.finish(job.id, JobStatus.CANCELLED, error="Cancelled.")
                return
            mapped = exc if isinstance(exc, SaveMeError) else map_ytdlp_error(exc, home=home)
            log.info("download failed for %s: %s", job.url, mapped.message)
            manager.finish(
                job.id,
                JobStatus.FAILED,
                error=sanitize_message(mapped.detail or mapped.message, home=home),
                error_code=mapped.code,
            )
            return

        output = self._resolve_output(info)

        # `%(title)s` is remote, attacker-controlled metadata. yt-dlp sanitizes
        # separators, but verify containment rather than trusting it.
        if output:
            try:
                resolved = Path(output).resolve()
                if not resolved.is_relative_to(home.resolve()):
                    manager.finish(
                        job.id,
                        JobStatus.FAILED,
                        error="Refusing to report a file written outside the download directory.",
                        error_code="path_escape",
                    )
                    return
                output = str(resolved)
            except OSError as exc:
                log.debug("could not resolve output path %s: %s", output, exc)

        # Apply a rename the user asked for while this was still running. It
        # has to happen here rather than at request time: until now there was no
        # stable file to move -- `output_path` was None and `job.filename` was a
        # transient per-stream basename that the progress hook rewrote each tick.
        if output and job.desired_filename:
            output = self._apply_desired_name(job, Path(output), home) or output

        if job.title is None:
            title = info.get("title")
            if title:
                manager.update(job.id, title=str(title))
        if output:
            manager.update(job.id, filename=Path(output).name)

        manager.finish(job.id, JobStatus.COMPLETED, output_path=output)

    def _apply_desired_name(self, job: Job, current: Path, home: Path) -> str | None:
        """Rename the finished file. Returns the new path, or None to keep the old.

        Never fatal: the download succeeded, and losing the requested name is a
        far better outcome than reporting a failure for a file that is on disk.
        """
        from .filenames import InvalidFilenameError, is_case_only_change, target_for

        assert job.desired_filename is not None
        try:
            target = target_for(current, job.desired_filename)
        except InvalidFilenameError as exc:
            log.warning("ignoring rename for %s: %s", job.id, exc.message)
            return None

        try:
            resolved = target.resolve()
            if not resolved.is_relative_to(home.resolve()):
                log.warning("ignoring rename for %s: target escapes the download dir", job.id)
                return None
            if resolved.exists() and not is_case_only_change(current.resolve(), resolved):
                log.warning("ignoring rename for %s: %s already exists", job.id, resolved.name)
                return None
            os.replace(current, resolved)
        except OSError as exc:
            log.warning("could not rename %s to %s: %s", current.name, target.name, exc)
            return None
        return str(resolved)


def _caused_by_cancel(exc: BaseException) -> bool:
    """A hook-raised cancel may escape re-wrapped in DownloadError."""
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if isinstance(current, _Cancelled):
            return True
        info = getattr(current, "exc_info", None)
        nxt = info[1] if info else None
        current = nxt if nxt is not current else current.__cause__
    try:
        from yt_dlp.utils import DownloadCancelled

        if isinstance(exc, DownloadCancelled):
            return True
    except ImportError:  # pragma: no cover
        pass
    return False
