"""Format presets and their mapping to yt-dlp options.

Everything here is a pure function of (preset, ffmpeg availability) so it can be
tested without touching the network or the filesystem.
"""

from __future__ import annotations

import sys
from enum import StrEnum
from typing import Any


class FormatPreset(StrEnum):
    BEST = "best"
    P1080 = "1080p"
    P720 = "720p"
    AUDIO_MP3 = "audio-mp3"
    AUDIO_M4A = "audio-m4a"


PRESET_LABELS: dict[FormatPreset, str] = {
    FormatPreset.BEST: "Best (video + audio)",
    FormatPreset.P1080: "1080p",
    FormatPreset.P720: "720p",
    FormatPreset.AUDIO_MP3: "Audio only (MP3)",
    FormatPreset.AUDIO_M4A: "Audio only (M4A)",
}

AUDIO_PRESETS = frozenset({FormatPreset.AUDIO_MP3, FormatPreset.AUDIO_M4A})

# `bv*` = best video-only OR best video-with-audio; `ba` = best audio-only;
# `b` = best single pre-merged file.
#
# The `?` in `[height<=?1080]` makes the comparison *lenient*: formats that do
# not report a height (audio streams, and some extractors) pass the filter
# instead of being dropped, which is what otherwise produces spurious
# "Requested format is not available" errors. The trailing `/bv*+ba/b` is a
# second safety net for sites whose formats all exceed the cap.
VIDEO_SELECTORS: dict[FormatPreset, str] = {
    FormatPreset.BEST: "bv*+ba/b",
    FormatPreset.P1080: "bv*[height<=?1080]+ba/b[height<=?1080]/bv*+ba/b",
    FormatPreset.P720: "bv*[height<=?720]+ba/b[height<=?720]/bv*+ba/b",
}

AUDIO_SELECTORS: dict[FormatPreset, str] = {
    FormatPreset.AUDIO_MP3: "ba/b",
    FormatPreset.AUDIO_M4A: "ba[ext=m4a]/ba/b",
}

_AUDIO_CODEC: dict[FormatPreset, tuple[str, str]] = {
    # preset -> (preferredcodec, preferredquality)
    FormatPreset.AUDIO_MP3: ("mp3", "192"),
    FormatPreset.AUDIO_M4A: ("m4a", "0"),
}


def requires_ffmpeg(preset: FormatPreset) -> bool:
    """Audio presets cannot work at all without ffmpeg (extraction/conversion).

    Video presets degrade instead: yt-dlp falls back to pre-merged progressive
    formats, which is lower quality but still a usable file.
    """
    return preset in AUDIO_PRESETS


def preset_opts(preset: FormatPreset, *, ffmpeg_available: bool = True) -> dict[str, Any]:
    """Map a preset to the yt-dlp options that implement it."""
    if preset in VIDEO_SELECTORS:
        opts: dict[str, Any] = {"format": VIDEO_SELECTORS[preset]}
        if ffmpeg_available:
            # Both of these invoke ffmpeg; without it yt-dlp errors at
            # postprocess time rather than degrading, so drop them entirely.
            opts["merge_output_format"] = "mp4/mkv"
            opts["postprocessors"] = [{"key": "FFmpegMetadata", "add_metadata": True}]
        return opts

    if preset in AUDIO_SELECTORS:
        if not ffmpeg_available:
            raise ValueError(f"preset {preset.value!r} requires ffmpeg")
        codec, quality = _AUDIO_CODEC[preset]
        return {
            "format": AUDIO_SELECTORS[preset],
            "postprocessors": [
                {
                    "key": "FFmpegExtractAudio",
                    "preferredcodec": codec,
                    "preferredquality": quality,
                },
                {"key": "FFmpegMetadata", "add_metadata": True},
            ],
        }

    raise ValueError(f"no yt-dlp options defined for preset {preset!r}")


# The `[%(id)s]` suffix keeps names unique even after the title is truncated.
# `.200B` truncates to *bytes*, not characters: a 200-character CJK title is
# 600 bytes and overflows the 255-byte filename limit on ext4/APFS.
SINGLE_OUTTMPL = "%(title).200B [%(id)s].%(ext)s"
PLAYLIST_OUTTMPL = (
    "%(playlist_title,playlist,uploader|Playlist)s/"
    "%(playlist_index)03d - %(title).150B [%(id)s].%(ext)s"
)

# Windows MAX_PATH is 260 characters unless long paths are enabled in the
# registry. Leave headroom for the extension and yt-dlp's `.partN` suffixes.
_WINDOWS_PATH_BUDGET = 240
_MIN_TRIM = 60


def trim_file_name_for(download_dir: str, *, in_playlist: bool) -> int:
    """Pick `trim_file_name` from the path budget left after the download dir.

    On POSIX the limit is per-component (255 bytes), so a fixed 200 is fine.
    On Windows the limit is on the *whole* path, so a deep download directory
    plus a playlist subfolder can overflow with a perfectly legal filename.
    """
    if sys.platform != "win32":
        return 200
    # Reserve room for the playlist subfolder, which is itself templated.
    reserved = len(download_dir) + (100 if in_playlist else 0)
    return max(_MIN_TRIM, _WINDOWS_PATH_BUDGET - reserved)


def output_opts(download_dir: str, *, in_playlist: bool) -> dict[str, Any]:
    """Output template and paths.

    `outtmpl` stays *relative* and the directory lives in `paths["home"]` — that
    is what lets the download directory change at runtime without rewriting
    template strings.

    There is deliberately no `paths["temp"]`. yt-dlp does not create nested
    subdirectories under the temp root, so as soon as the template has a
    playlist subfolder the `.part` rename fails with ENOENT. Leaving partial
    files beside their final destination is yt-dlp's own default, matches what
    the CLI does, and removes the cross-directory move altogether.
    """
    return {
        "outtmpl": {"default": PLAYLIST_OUTTMPL if in_playlist else SINGLE_OUTTMPL},
        "paths": {"home": download_dir},
        "windowsfilenames": sys.platform == "win32",
        "trim_file_name": trim_file_name_for(download_dir, in_playlist=in_playlist),
        "overwrites": False,
        "continuedl": True,
    }
