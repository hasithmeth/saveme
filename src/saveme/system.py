"""Detection of the external tools saveme depends on."""

from __future__ import annotations

import logging
import platform
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from .config import Settings

log = logging.getLogger(__name__)

FFmpegSource = Literal["configured", "path", "bundled", "missing"]

INSTALL_HINTS: dict[str, str] = {
    "Linux": "sudo apt install -y ffmpeg",
    "Darwin": "brew install ffmpeg",
    "Windows": "winget install Gyan.FFmpeg",
}
FALLBACK_HINT = "uv sync --extra ffmpeg"


@dataclass(frozen=True)
class FFmpegInfo:
    available: bool
    path: str | None = None
    version: str | None = None
    source: FFmpegSource = "missing"
    has_ffprobe: bool = False
    install_hint: str = FALLBACK_HINT

    def as_dict(self) -> dict[str, object]:
        return {
            "available": self.available,
            "path": self.path,
            "version": self.version,
            "source": self.source,
            "has_ffprobe": self.has_ffprobe,
            "install_hint": self.install_hint,
        }


def _install_hint() -> str:
    return INSTALL_HINTS.get(platform.system(), FALLBACK_HINT)


def _binary_in(location: Path) -> Path | None:
    """`ffmpeg_location` may be the binary itself or its containing directory."""
    if location.is_file():
        return location
    if location.is_dir():
        found = shutil.which("ffmpeg", path=str(location))
        return Path(found) if found else None
    return None


def _probe_version(binary: Path) -> str | None:
    try:
        result = subprocess.run(  # noqa: S603 - path comes from our own resolution
            [str(binary), "-version"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        log.debug("ffmpeg -version failed for %s: %s", binary, exc)
        return None
    first = (result.stdout or result.stderr or "").splitlines()
    if not first:
        return None
    parts = first[0].split()
    # "ffmpeg version 6.1.1-3ubuntu5 Copyright (c) ..."
    return parts[2] if len(parts) > 2 and parts[0] == "ffmpeg" else first[0].strip()


def detect_ffmpeg(settings: Settings) -> FFmpegInfo:
    """Resolve ffmpeg: configured location -> PATH -> bundled wheel -> missing."""
    hint = _install_hint()

    candidates: list[tuple[Path, FFmpegSource]] = []

    if settings.ffmpeg_location:
        binary = _binary_in(settings.ffmpeg_location)
        if binary:
            candidates.append((binary, "configured"))
        else:
            log.warning(
                "SAVEME_FFMPEG_LOCATION=%s does not contain an ffmpeg binary",
                settings.ffmpeg_location,
            )

    if found := shutil.which("ffmpeg"):
        candidates.append((Path(found), "path"))

    try:  # optional dependency: saveme[ffmpeg]
        import imageio_ffmpeg

        candidates.append((Path(imageio_ffmpeg.get_ffmpeg_exe()), "bundled"))
    except Exception as exc:  # noqa: BLE001 - absent or broken, either way skip it
        log.debug("imageio-ffmpeg unavailable: %s", exc)

    for binary, source in candidates:
        version = _probe_version(binary)
        if version is None:
            continue
        # imageio-ffmpeg ships ffmpeg but not ffprobe; yt-dlp uses ffprobe for
        # some format detection, so surface it rather than silently degrading.
        probe_dir = str(binary.parent)
        has_ffprobe = bool(shutil.which("ffprobe", path=probe_dir) or shutil.which("ffprobe"))
        return FFmpegInfo(
            available=True,
            path=str(binary),
            version=version,
            source=source,
            has_ffprobe=has_ffprobe,
            install_hint=hint,
        )

    return FFmpegInfo(available=False, source="missing", install_hint=hint)


def ytdlp_version() -> str:
    try:
        from yt_dlp.version import __version__

        return __version__
    except Exception:  # noqa: BLE001 # pragma: no cover
        return "unknown"
