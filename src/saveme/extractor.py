"""Metadata extraction and normalization of yt-dlp's raw info dicts."""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any
from urllib.parse import urlsplit

from .coerce import as_int
from .config import Settings
from .errors import ExtractionFailedError, InvalidURLError, SaveMeError, map_ytdlp_error
from .models import ExtractResponse, FormatSummary, PlaylistInfo, VideoInfo
from .system import FFmpegInfo
from .ytdl import base_opts

log = logging.getLogger(__name__)

PLAYLIST_TYPES = frozenset({"playlist", "multi_video"})
FLAT_TYPES = frozenset({"url", "url_transparent"})


def validate_url(raw: str, settings: Settings) -> str:
    url = (raw or "").strip()
    if not url:
        raise InvalidURLError("URL cannot be empty.")
    parts = urlsplit(url)
    if not parts.scheme:
        raise InvalidURLError("URL must include a scheme, e.g. https://")
    if parts.scheme.lower() not in settings.allowed_url_schemes:
        allowed = ", ".join(sorted(settings.allowed_url_schemes))
        raise InvalidURLError(f"Scheme {parts.scheme!r} is not allowed. Allowed: {allowed}.")
    if not parts.netloc:
        raise InvalidURLError("URL is missing a host.")
    return url


def format_duration(seconds: float | None) -> str | None:
    if seconds is None:
        return None
    try:
        total = int(float(seconds))
    except (TypeError, ValueError):
        return None
    if total < 0:
        return None
    hours, rest = divmod(total, 3600)
    minutes, secs = divmod(rest, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes}:{secs:02d}"


def pick_thumbnail(raw: dict[str, Any]) -> str | None:
    """Never synthesize a thumbnail URL.

    Guessing `i.ytimg.com/vi/<id>/hqdefault.jpg` is YouTube-only, produces broken
    images everywhere else, and leaks the user's IP to Google for non-Google
    content. The UI renders a CSS placeholder when this returns None.
    """
    direct = raw.get("thumbnail")
    if isinstance(direct, str) and direct:
        return direct
    thumbnails = raw.get("thumbnails")
    if isinstance(thumbnails, list) and thumbnails:
        usable = [t for t in thumbnails if isinstance(t, dict) and t.get("url")]
        if usable:
            best = max(
                usable,
                key=lambda t: (
                    t.get("preference") if isinstance(t.get("preference"), int | float) else -999,
                    t.get("width") or 0,
                ),
            )
            return best.get("url")
    return None


def summarize_formats(formats: list[Any]) -> list[FormatSummary]:
    summaries: list[FormatSummary] = []
    seen: set[str] = set()
    for item in formats:
        if not isinstance(item, dict):
            continue
        format_id = item.get("format_id")
        if not format_id or format_id in seen:
            continue
        seen.add(format_id)
        resolution = item.get("resolution")
        if not resolution and item.get("width") and item.get("height"):
            resolution = f"{item['width']}x{item['height']}"
        summaries.append(
            FormatSummary(
                format_id=str(format_id),
                ext=item.get("ext"),
                resolution=resolution,
                fps=item.get("fps"),
                vcodec=item.get("vcodec"),
                acodec=item.get("acodec"),
                # Extractors set these with parse_filesize()/float_or_none(),
                # both of which return floats -- straight into an `int | None`
                # pydantic field. Uncoerced, one such format 500s /api/extract.
                filesize=as_int(item.get("filesize")),
                filesize_approx=as_int(item.get("filesize_approx")),
                tbr=item.get("tbr"),
            )
        )
    return summaries


def normalize_video(
    raw: dict[str, Any], *, flat: bool, playlist_index: int | None = None
) -> VideoInfo:
    """Assume nothing.

    Flat playlist entries frequently carry only id/title/url — no duration, no
    thumbnail, no uploader — so every field goes through .get() with fallbacks.
    """
    duration = raw.get("duration")
    formats = raw.get("formats")
    return VideoInfo(
        id=str(raw.get("id") or raw.get("url") or ""),
        title=str(raw.get("title") or raw.get("id") or "Untitled"),
        url=raw.get("webpage_url") or raw.get("original_url") or raw.get("url"),
        uploader=raw.get("uploader") or raw.get("channel") or raw.get("creator"),
        duration=duration,
        duration_string=raw.get("duration_string") or format_duration(duration),
        thumbnail=pick_thumbnail(raw),
        extractor=raw.get("extractor_key") or raw.get("ie_key") or raw.get("extractor"),
        live_status=raw.get("live_status"),
        is_flat=flat,
        playlist_index=raw.get("playlist_index") or playlist_index,
        formats=None if flat or not formats else summarize_formats(formats),
    )


def _iter_entries(raw: dict[str, Any], depth: int = 0) -> list[dict[str, Any]]:
    """Flatten one level of nested playlists.

    YouTube channel URLs return a playlist whose entries are themselves
    playlists (the Videos / Shorts / Live tabs). Without flattening, the UI
    shows a handful of untitled rows instead of the videos.
    """
    out: list[dict[str, Any]] = []
    for entry in raw.get("entries") or []:
        if not isinstance(entry, dict):
            continue
        if entry.get("_type") in PLAYLIST_TYPES and depth < 2:
            out.extend(_iter_entries(entry, depth + 1))
        else:
            out.append(entry)
    return out


def normalize(raw: dict[str, Any], *, entry_limit: int) -> ExtractResponse:
    kind = raw.get("_type")

    if kind in PLAYLIST_TYPES:
        entries = _iter_entries(raw)
        truncated = len(entries) > entry_limit
        entries = entries[:entry_limit]
        # 1-based, and assigned from the flattened order so it matches what the
        # user sees. Entries that share a URL are only separable by this.
        videos = [
            normalize_video(e, flat=e.get("_type") in FLAT_TYPES, playlist_index=i)
            for i, e in enumerate(entries, start=1)
        ]
        playlist = PlaylistInfo(
            id=str(raw.get("id") or raw.get("webpage_url") or ""),
            title=str(raw.get("title") or raw.get("id") or "Playlist"),
            uploader=raw.get("uploader") or raw.get("channel"),
            entry_count=len(videos),
            truncated=truncated,
            entries=videos,
        )
        return ExtractResponse(kind="playlist", playlist=playlist)

    flat = kind in FLAT_TYPES
    return ExtractResponse(kind="video", video=normalize_video(raw, flat=flat))


class Extractor:
    """Resolved via `Depends` so tests can substitute a fake without patching."""

    def __init__(self, settings: Settings, ffmpeg: FFmpegInfo | None = None) -> None:
        self.settings = settings
        self.ffmpeg = ffmpeg
        # The default executor is shared with anything else using to_thread;
        # without this cap, mashing Extract could occupy every worker.
        self._semaphore = asyncio.Semaphore(4)

    def _opts(self, *, flat: bool, force_playlist: bool) -> dict[str, Any]:
        opts = base_opts(self.settings, self.ffmpeg)
        opts.update(
            {
                "skip_download": True,
                "playlist_items": f"1:{self.settings.playlist_entry_limit}",
            }
        )
        if flat:
            # Fully resolves a top-level single video but leaves playlist
            # entries unresolved: a 200-video playlist costs one request, not
            # two hundred.
            opts["extract_flat"] = "in_playlist"
        if force_playlist:
            opts["noplaylist"] = False
        return opts

    def extract_sync(self, url: str, *, flat: bool = True, force_playlist: bool = False) -> dict:
        from yt_dlp import YoutubeDL

        opts = self._opts(flat=flat, force_playlist=force_playlist)
        try:
            with YoutubeDL(opts) as ydl:
                info = ydl.extract_info(url, download=False)
                if info is None:
                    raise ExtractionFailedError(
                        "yt-dlp returned no information for this URL."
                    )
                return ydl.sanitize_info(info)
        except SaveMeError:
            raise
        except Exception as exc:  # noqa: BLE001 - mapped to a structured error
            raise map_ytdlp_error(exc) from exc

    async def _run(self, *args: Any, **kwargs: Any) -> dict:
        """Safety net: map anything that escapes, not only what extract_sync
        already caught, so a raw yt-dlp exception can never reach the client."""
        try:
            return await asyncio.to_thread(self.extract_sync, *args, **kwargs)
        except SaveMeError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise map_ytdlp_error(exc, home=self.settings.download_dir.parent) from exc

    async def extract(self, url: str, *, force_playlist: bool = False) -> ExtractResponse:
        url = validate_url(url, self.settings)
        started = time.monotonic()
        async with self._semaphore:
            raw = await self._run(url, flat=True, force_playlist=force_playlist)

        # A bare top-level "url" result means the extractor handed us a redirect
        # it did not follow. Resolve it once, with no recursion beyond that.
        if raw.get("_type") in FLAT_TYPES and raw.get("url") and raw.get("url") != url:
            async with self._semaphore:
                try:
                    raw = await self._run(raw["url"], flat=False)
                except Exception as exc:  # noqa: BLE001 - keep the flat result
                    log.debug("follow-up extraction failed for %s: %s", raw.get("url"), exc)

        response = normalize(raw, entry_limit=self.settings.playlist_entry_limit)
        response.elapsed_ms = int((time.monotonic() - started) * 1000)
        return response
