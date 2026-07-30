from __future__ import annotations

import pytest

from saveme.formats import (
    AUDIO_PRESETS,
    PRESET_LABELS,
    FormatPreset,
    output_opts,
    preset_opts,
    requires_ffmpeg,
    trim_file_name_for,
)

EXPECTED_SELECTORS = {
    FormatPreset.BEST: "bv*+ba/b",
    FormatPreset.P1080: "bv*[height<=?1080]+ba/b[height<=?1080]/bv*+ba/b",
    FormatPreset.P720: "bv*[height<=?720]+ba/b[height<=?720]/bv*+ba/b",
    FormatPreset.AUDIO_MP3: "ba/b",
    FormatPreset.AUDIO_M4A: "ba[ext=m4a]/ba/b",
}


@pytest.mark.parametrize("preset", list(FormatPreset))
def test_every_preset_has_a_mapping(preset: FormatPreset) -> None:
    """A new preset without an option mapping must fail the suite, not ship."""
    opts = preset_opts(preset, ffmpeg_available=True)
    assert opts["format"] == EXPECTED_SELECTORS[preset]
    assert preset in PRESET_LABELS


@pytest.mark.parametrize("preset", [FormatPreset.BEST, FormatPreset.P1080, FormatPreset.P720])
def test_video_presets_merge_and_tag(preset: FormatPreset) -> None:
    opts = preset_opts(preset, ffmpeg_available=True)
    assert opts["merge_output_format"] == "mp4/mkv"
    assert {p["key"] for p in opts["postprocessors"]} == {"FFmpegMetadata"}


@pytest.mark.parametrize("preset", [FormatPreset.P1080, FormatPreset.P720])
def test_height_filters_are_lenient(preset: FormatPreset) -> None:
    """`<=?` keeps formats that report no height instead of filtering them out."""
    assert "<=?" in preset_opts(preset)["format"]
    assert preset_opts(preset)["format"].endswith("/bv*+ba/b")


@pytest.mark.parametrize(
    ("preset", "codec", "quality"),
    [(FormatPreset.AUDIO_MP3, "mp3", "192"), (FormatPreset.AUDIO_M4A, "m4a", "0")],
)
def test_audio_presets_extract_audio(preset: FormatPreset, codec: str, quality: str) -> None:
    opts = preset_opts(preset, ffmpeg_available=True)
    extract = next(p for p in opts["postprocessors"] if p["key"] == "FFmpegExtractAudio")
    assert extract["preferredcodec"] == codec
    assert extract["preferredquality"] == quality
    assert "merge_output_format" not in opts


@pytest.mark.parametrize("preset", [FormatPreset.BEST, FormatPreset.P1080, FormatPreset.P720])
def test_video_presets_drop_postprocessors_without_ffmpeg(preset: FormatPreset) -> None:
    """Video degrades rather than failing; the postprocessors must go, or
    yt-dlp errors at postprocess time instead."""
    opts = preset_opts(preset, ffmpeg_available=False)
    assert "postprocessors" not in opts
    assert "merge_output_format" not in opts
    assert opts["format"] == EXPECTED_SELECTORS[preset]


@pytest.mark.parametrize("preset", sorted(AUDIO_PRESETS))
def test_audio_presets_refuse_without_ffmpeg(preset: FormatPreset) -> None:
    assert requires_ffmpeg(preset) is True
    with pytest.raises(ValueError, match="requires ffmpeg"):
        preset_opts(preset, ffmpeg_available=False)


@pytest.mark.parametrize("preset", [FormatPreset.BEST, FormatPreset.P1080, FormatPreset.P720])
def test_video_presets_do_not_require_ffmpeg(preset: FormatPreset) -> None:
    assert requires_ffmpeg(preset) is False


def test_output_opts_keeps_template_relative() -> None:
    """The directory lives in paths['home'] so it can change at runtime."""
    opts = output_opts("/data/dl", in_playlist=False)
    # No "temp": yt-dlp does not create nested subdirectories under a temp
    # root, so a playlist subfolder makes the .part rename fail with ENOENT.
    assert opts["paths"] == {"home": "/data/dl"}
    assert not opts["outtmpl"]["default"].startswith("/")
    assert opts["overwrites"] is False
    assert opts["continuedl"] is True


def test_playlist_template_adds_a_subfolder() -> None:
    single = output_opts("/data/dl", in_playlist=False)["outtmpl"]["default"]
    playlist = output_opts("/data/dl", in_playlist=True)["outtmpl"]["default"]
    assert "/" not in single
    assert playlist.count("/") == 1
    assert "%(playlist_index)03d" in playlist


def test_trim_budget_is_fixed_on_posix(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("saveme.formats.sys.platform", "linux")
    assert trim_file_name_for("/a/very/deep/path" * 10, in_playlist=True) == 200


def test_trim_budget_shrinks_with_path_depth_on_windows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Windows caps the whole path at 260, not each component."""
    monkeypatch.setattr("saveme.formats.sys.platform", "win32")
    shallow = trim_file_name_for("C:\\dl", in_playlist=False)
    deep = trim_file_name_for("C:\\Users\\someone\\Videos\\saved\\from\\the\\web", in_playlist=True)
    assert shallow > deep >= 60


# -- filename safety (exercises yt-dlp's real sanitizer) -------------------


@pytest.mark.parametrize(
    "title",
    [
        "../../etc/passwd",
        "a/b/c",
        "..\\..\\windows\\system32",
        "CON",
        "x" * 500,
        "日本語" * 200,
        "trailing dots...",
        "null\x00byte",
    ],
)
def test_remote_titles_cannot_escape_the_download_dir(tmp_path, title: str) -> None:
    """`%(title)s` is attacker-controlled metadata. yt-dlp replaces path
    separators, but verify it rather than trusting it."""
    from pathlib import Path

    from yt_dlp import YoutubeDL

    home = tmp_path / "dl"
    opts = output_opts(str(home), in_playlist=False)
    with YoutubeDL({**opts, "quiet": True}) as ydl:
        produced = Path(ydl.prepare_filename({"title": title, "id": "ID1", "ext": "mp4"}))

    assert produced.parent == home, f"{title!r} escaped to {produced.parent}"
    assert len(produced.name.encode()) <= 255, "filename exceeds the filesystem limit"


def test_playlist_titles_stay_one_level_deep(tmp_path) -> None:
    from pathlib import Path

    from yt_dlp import YoutubeDL

    home = tmp_path / "dl"
    opts = output_opts(str(home), in_playlist=True)
    info = {
        "playlist_title": "../escape/attempt",
        "playlist_index": 2,
        "title": "../../also/bad",
        "id": "ID1",
        "ext": "mp4",
    }
    with YoutubeDL({**opts, "quiet": True}) as ydl:
        produced = Path(ydl.prepare_filename(info))

    assert produced.parent.parent == home
    assert home in produced.parents


def test_playlist_template_falls_back_when_no_playlist_title(tmp_path) -> None:
    """The alternate-field syntax must degrade, not render an empty folder."""
    from pathlib import Path

    from yt_dlp import YoutubeDL

    home = tmp_path / "dl"
    opts = output_opts(str(home), in_playlist=True)
    with YoutubeDL({**opts, "quiet": True}) as ydl:
        produced = Path(
            ydl.prepare_filename({"title": "Solo", "id": "ID1", "ext": "mp4", "playlist_index": 1})
        )
    assert produced.parent == home / "Playlist"
