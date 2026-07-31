"""Application errors and the yt-dlp exception -> HTTP mapping."""

from __future__ import annotations

import socket
from pathlib import Path
from typing import Any

_MAX_MESSAGE_LEN = 500


class SaveMeError(Exception):
    """Base class for everything the API turns into a structured JSON error."""

    status_code = 500
    code = "internal_error"

    def __init__(self, message: str, *, detail: str | None = None, **extra: Any) -> None:
        super().__init__(message)
        self.message = message
        self.detail = detail
        self.extra = extra


class InvalidURLError(SaveMeError):
    status_code = 400
    code = "invalid_url"


class UnsupportedURLError(SaveMeError):
    status_code = 400
    code = "unsupported_url"


class GeoRestrictedContentError(SaveMeError):
    status_code = 451
    code = "geo_restricted"


class ExtractionFailedError(SaveMeError):
    status_code = 422
    code = "extraction_failed"


class ExtractorFailureError(SaveMeError):
    status_code = 502
    code = "extractor_error"


class DownloadFailedError(SaveMeError):
    status_code = 502
    code = "download_failed"


class PostProcessingFailedError(SaveMeError):
    status_code = 500
    code = "postprocessing_failed"


class NetworkError(SaveMeError):
    status_code = 504
    code = "network_error"


class ConfigError(SaveMeError):
    """Raised by path validation. `status_code` varies (422 vs 403)."""

    status_code = 422
    code = "invalid_config"

    def __init__(
        self,
        message: str,
        *,
        code: str | None = None,
        status_code: int | None = None,
        detail: str | None = None,
    ) -> None:
        super().__init__(message, detail=detail)
        if code is not None:
            self.code = code
        if status_code is not None:
            self.status_code = status_code


class JobConflictError(SaveMeError):
    status_code = 409
    code = "job_conflict"


class ServerControlError(SaveMeError):
    """saveme was asked to stop a server it does not own."""

    status_code = 409
    code = "server_not_ours"


class JobNotFoundError(SaveMeError):
    status_code = 404
    code = "job_not_found"


class FFmpegRequiredError(SaveMeError):
    status_code = 400
    code = "ffmpeg_required"


def sanitize_message(message: str, *, home: Path | None = None) -> str:
    """Strip local filesystem paths and truncate.

    yt-dlp error strings routinely embed the cookie file path, the output
    directory, and occasionally a URL query string carrying a token.
    """
    text = " ".join(str(message).split())
    home_path = home if home is not None else Path.home()
    home_str = str(home_path)
    # A home that is only a filesystem root would rewrite the prefix of every
    # absolute path in the message. Comparing against the anchor covers "/" and
    # the Windows spelling of the same degenerate case, "C:\".
    if home_str and home_str != home_path.anchor:
        text = text.replace(home_str, "~")
    if len(text) > _MAX_MESSAGE_LEN:
        text = text[: _MAX_MESSAGE_LEN - 1].rstrip() + "…"
    return text


def unwrap_ytdlp_error(exc: BaseException) -> BaseException:
    """Peel `DownloadError` wrappers off the real cause.

    yt-dlp wraps almost everything in `DownloadError` before it escapes
    `extract_info`, so a bare `except ExtractorError` rarely fires. The original
    exception is at `exc_info[1]` (a `sys.exc_info()` triple).
    """
    from yt_dlp.utils import DownloadError

    seen: set[int] = set()
    while isinstance(exc, DownloadError):
        if id(exc) in seen:
            break
        seen.add(id(exc))
        info = getattr(exc, "exc_info", None)
        inner = info[1] if info else None
        if inner is None or inner is exc:
            break
        exc = inner
    return exc


def map_ytdlp_error(exc: BaseException, *, home: Path | None = None) -> SaveMeError:
    """Translate a yt-dlp exception into a structured application error."""
    from yt_dlp.utils import (
        DownloadError,
        ExtractorError,
        GeoRestrictedError,
        PostProcessingError,
        UnsupportedError,
    )

    original = exc
    inner = unwrap_ytdlp_error(exc)
    message = sanitize_message(str(inner) or str(original), home=home)

    if isinstance(inner, UnsupportedError):
        return UnsupportedURLError(
            "No extractor supports this URL. It may not be a media page, "
            "or yt-dlp may need updating.",
            detail=message,
        )
    if isinstance(inner, GeoRestrictedError):
        return GeoRestrictedContentError(
            "This content is not available in your region.", detail=message
        )
    if isinstance(inner, PostProcessingError):
        return PostProcessingFailedError(
            "Postprocessing failed (merge or audio conversion).", detail=message
        )
    if isinstance(inner, ExtractorError):
        if getattr(inner, "expected", False):
            return ExtractionFailedError(message)
        return ExtractorFailureError("The extractor failed on this URL.", detail=message)
    if isinstance(inner, socket.timeout | TimeoutError):
        return NetworkError("Timed out talking to the site.", detail=message)
    if isinstance(original, DownloadError) or isinstance(inner, DownloadError):
        return DownloadFailedError("Download failed.", detail=message)
    if isinstance(inner, OSError):
        return NetworkError("Network or filesystem error.", detail=message)
    return SaveMeError(message or "Unexpected error.", detail=None)
