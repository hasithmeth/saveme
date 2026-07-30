"""Shared yt-dlp option construction."""

from __future__ import annotations

import logging
from functools import lru_cache
from typing import Any

from .config import Settings
from .system import FFmpegInfo

log = logging.getLogger(__name__)

# Values of SAVEME_IMPERSONATE that mean "do not impersonate".
_IMPERSONATE_OFF = frozenset({"", "off", "false", "no", "none", "0"})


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


@lru_cache(maxsize=8)
def _target_available(target: Any) -> bool:
    """Ask yt-dlp whether it can actually impersonate `target`.

    Checking that `curl_cffi` imports is not enough: yt-dlp refuses several
    curl_cffi version ranges outright, and when it does, no impersonation
    handler is registered at all. Trusting the import would set the
    `impersonate` option regardless — and `YoutubeDL` raises from its
    *constructor* when the target is unavailable, which would turn a
    site-specific problem into every download failing.
    """
    from yt_dlp import YoutubeDL

    try:
        with YoutubeDL({"quiet": True, "no_warnings": True}) as ydl:
            # Private, but it is the only way to ask; yt-dlp itself marks it
            # "TODO(future): make available as public API".
            return bool(ydl._impersonate_target_available(target))
    except Exception:  # noqa: BLE001 - a capability probe must never break a download
        log.debug("could not probe impersonation support", exc_info=True)
        return False


def impersonate_target(settings: Settings) -> Any | None:
    """Resolve the configured impersonation target, or None to not impersonate."""
    raw = (settings.impersonate or "").strip().lower()
    if raw in _IMPERSONATE_OFF:
        return None

    from yt_dlp.networking.impersonate import ImpersonateTarget

    if raw == "auto":
        target = ImpersonateTarget()  # matches any client the backend supports
    else:
        try:
            target = ImpersonateTarget.from_str(raw)
        except ValueError:
            log.warning("ignoring invalid impersonate target %r; not impersonating", raw)
            return None

    if not _target_available(target):
        # Degrade instead of failing. Only some sites need impersonation, and
        # refusing to start would punish every other site for a missing
        # optional dependency.
        log.warning(
            "impersonation is configured (%s) but no backend supports it — "
            "install the 'curl-cffi' extra. Sites that fingerprint TLS will "
            "fail with 403 until then.",
            raw,
        )
        return None
    return target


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

    # Set globally, not per-extractor. yt-dlp hands this to the request
    # handler (networking/impersonate.py), which applies it to any request
    # that does not carry its own — so it covers the media fetch too, not just
    # the metadata calls the extractor marks. That fetch is where sites which
    # fingerprint TLS return 403, and no extractor opts it in.
    target = impersonate_target(settings)
    if target is not None:
        opts["impersonate"] = target

    if settings.cookies_file:
        opts["cookiefile"] = str(settings.cookies_file)
    if settings.cookies_from_browser:
        browser, _, profile = settings.cookies_from_browser.partition(":")
        # (browser, profile, keyring, container)
        opts["cookiesfrombrowser"] = (browser, profile or None, None, None)
    if ffmpeg and ffmpeg.available and ffmpeg.path:
        opts["ffmpeg_location"] = ffmpeg.path
    return opts
