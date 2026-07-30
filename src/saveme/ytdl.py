"""Shared yt-dlp option construction."""

from __future__ import annotations

import logging
from typing import Any

from .config import Settings
from .system import FFmpegInfo

log = logging.getLogger(__name__)


class _RoutedLogger:
    """Send yt-dlp's chatter to `logging` instead of stdout."""

    def debug(self, msg: str) -> None:
        log.debug("%s", msg)

    def info(self, msg: str) -> None:  # pragma: no cover - yt-dlp rarely calls this
        log.debug("%s", msg)

    def warning(self, msg: str) -> None:
        log.debug("yt-dlp: %s", msg)

    def error(self, msg: str) -> None:
        log.warning("yt-dlp: %s", msg)


def base_opts(settings: Settings, ffmpeg: FFmpegInfo | None = None) -> dict[str, Any]:
    opts: dict[str, Any] = {
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "noplaylist": False,
        # Must be False, not 'only_download'. yt-dlp checks this with a plain
        # truthiness test, so any non-empty string makes `trouble()` swallow
        # extraction errors and return None instead of raising -- which loses
        # the real cause and reports every failure as a generic error. We
        # extract one URL at a time (playlist entries stay unresolved via
        # extract_flat), so there is nothing to keep going past anyway.
        "ignoreerrors": False,
        "socket_timeout": 20,
        "retries": 3,
        "fragment_retries": 3,
        "extractor_retries": 2,
        "logger": _RoutedLogger(),
        "consoletitle": False,
        "color": {"stdout": "no_color", "stderr": "no_color"},
    }

    if settings.cookies_file:
        opts["cookiefile"] = str(settings.cookies_file)
    if settings.cookies_from_browser:
        browser, _, profile = settings.cookies_from_browser.partition(":")
        # (browser, profile, keyring, container)
        opts["cookiesfrombrowser"] = (browser, profile or None, None, None)
    if ffmpeg and ffmpeg.available and ffmpeg.path:
        opts["ffmpeg_location"] = ffmpeg.path
    return opts
