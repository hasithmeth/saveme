from __future__ import annotations

import os
from pathlib import Path

import pytest

from saveme.config import Settings
from saveme.errors import (
    DownloadFailedError,
    ExtractionFailedError,
    ExtractorFailureError,
    GeoRestrictedContentError,
    InvalidURLError,
    NetworkError,
    SaveMeError,
    UnsupportedURLError,
    map_ytdlp_error,
    sanitize_message,
    unwrap_ytdlp_error,
)
from saveme.extractor import (
    format_duration,
    normalize,
    normalize_video,
    pick_thumbnail,
    summarize_formats,
    validate_url,
)

# -- URL validation --------------------------------------------------------


@pytest.mark.parametrize("url", ["", "   ", "not a url", "ftp://x/y", "file:///etc/passwd"])
def test_rejects_bad_urls(settings: Settings, url: str) -> None:
    with pytest.raises(InvalidURLError):
        validate_url(url, settings)


def test_accepts_http_and_https(settings: Settings) -> None:
    assert validate_url(" https://example.com/v ", settings) == "https://example.com/v"
    assert validate_url("http://example.com/v", settings) == "http://example.com/v"


def test_rejects_scheme_only_url(settings: Settings) -> None:
    with pytest.raises(InvalidURLError, match="host"):
        validate_url("https://", settings)


# -- normalization ---------------------------------------------------------


def test_single_video_without_type_key(single_video_info: dict) -> None:
    result = normalize(single_video_info, entry_limit=500)
    assert result.kind == "video"
    assert result.playlist is None
    video = result.video
    assert video is not None
    assert video.title.startswith("Big Buck Bunny")
    assert video.uploader == "Blender Foundation"
    assert video.duration_string == "10:35"
    assert video.is_flat is False


def test_thumbnail_prefers_highest_preference(single_video_info: dict) -> None:
    assert pick_thumbnail(single_video_info) == "https://example.com/thumb/maxres.jpg"


def test_no_thumbnail_is_none_not_a_guessed_url() -> None:
    """Synthesizing i.ytimg.com URLs breaks non-YouTube sites and leaks the
    user's IP to Google. The UI renders a placeholder instead."""
    assert pick_thumbnail({"id": "abc123"}) is None


def test_formats_are_summarized_and_deduped(single_video_info: dict) -> None:
    summaries = summarize_formats(single_video_info["formats"])
    assert [s.format_id for s in summaries] == ["137", "140", "18"]
    assert summaries[0].resolution == "1920x1080"


def test_playlist_shape(playlist_flat_info: dict) -> None:
    result = normalize(playlist_flat_info, entry_limit=500)
    assert result.kind == "playlist"
    assert result.video is None
    playlist = result.playlist
    assert playlist is not None
    assert playlist.entry_count == 3
    assert playlist.truncated is False
    assert [e.title for e in playlist.entries] == [
        "Big Buck Bunny",
        "Elephants Dream",
        "Sintel",
    ]
    assert all(e.is_flat for e in playlist.entries)


def test_flat_entries_tolerate_missing_fields(playlist_flat_info: dict) -> None:
    """Flat entries often carry only id/title/url — no KeyError allowed."""
    sparse = playlist_flat_info["entries"][1]
    assert set(sparse) == {"_type", "ie_key", "id", "title", "url"}
    video = normalize_video(sparse, flat=True)
    assert video.duration is None
    assert video.duration_string is None
    assert video.thumbnail is None
    assert video.uploader is None
    assert video.formats is None


def test_channel_tabs_are_flattened(channel_nested_info: dict) -> None:
    """A channel URL returns playlists-of-playlists; without flattening the UI
    would show three untitled rows instead of the videos."""
    result = normalize(channel_nested_info, entry_limit=500)
    assert result.kind == "playlist"
    titles = [e.title for e in result.playlist.entries]
    assert titles == ["Tab video one", "Tab video two", "A short"]


def test_multi_video_is_treated_as_a_playlist(playlist_flat_info: dict) -> None:
    raw = dict(playlist_flat_info, _type="multi_video")
    assert normalize(raw, entry_limit=500).kind == "playlist"


def test_truncation_is_reported(playlist_flat_info: dict) -> None:
    result = normalize(playlist_flat_info, entry_limit=2)
    assert result.playlist.truncated is True
    assert result.playlist.entry_count == 2


def test_bare_url_type_normalizes_as_a_flat_video() -> None:
    raw = {"_type": "url", "id": "x1", "title": "Redirect", "url": "https://example.com/x1"}
    result = normalize(raw, entry_limit=500)
    assert result.kind == "video"
    assert result.video.is_flat is True


def test_untitled_falls_back_to_id() -> None:
    assert normalize_video({"id": "zz"}, flat=True).title == "zz"
    assert normalize_video({}, flat=True).title == "Untitled"


@pytest.mark.parametrize(
    ("seconds", "expected"),
    [(0, "0:00"), (61, "1:01"), (635, "10:35"), (3661, "1:01:01"), (None, None), (-5, None)],
)
def test_duration_formatting(seconds, expected) -> None:
    assert format_duration(seconds) == expected


# -- error mapping ---------------------------------------------------------


def _ytdlp_errors():
    from yt_dlp.utils import (
        DownloadError,
        ExtractorError,
        GeoRestrictedError,
        UnsupportedError,
    )

    return DownloadError, ExtractorError, GeoRestrictedError, UnsupportedError


def test_unsupported_url_maps_to_400() -> None:
    _, _, _, UnsupportedError = _ytdlp_errors()
    mapped = map_ytdlp_error(UnsupportedError("https://example.com/nope"))
    assert isinstance(mapped, UnsupportedURLError)
    assert mapped.status_code == 400


def test_geo_restricted_maps_to_451() -> None:
    _, _, GeoRestrictedError, _ = _ytdlp_errors()
    mapped = map_ytdlp_error(GeoRestrictedError("blocked"))
    assert isinstance(mapped, GeoRestrictedContentError)
    assert mapped.status_code == 451


def test_expected_extractor_error_maps_to_422() -> None:
    _, ExtractorError, _, _ = _ytdlp_errors()
    mapped = map_ytdlp_error(ExtractorError("video unavailable", expected=True))
    assert isinstance(mapped, ExtractionFailedError)


def test_unexpected_extractor_error_maps_to_502() -> None:
    _, ExtractorError, _, _ = _ytdlp_errors()
    mapped = map_ytdlp_error(ExtractorError("parser exploded"))
    assert isinstance(mapped, ExtractorFailureError)


def test_download_error_wrapping_unsupported_is_unwrapped() -> None:
    """yt-dlp wraps nearly everything in DownloadError before it escapes
    extract_info, so a bare `except ExtractorError` almost never fires."""
    DownloadError, _, _, UnsupportedError = _ytdlp_errors()
    inner = UnsupportedError("https://example.com/nope")
    wrapped = DownloadError("ERROR: Unsupported URL", (type(inner), inner, None))

    assert unwrap_ytdlp_error(wrapped) is inner
    mapped = map_ytdlp_error(wrapped)
    assert isinstance(mapped, UnsupportedURLError)
    assert mapped.status_code == 400


def test_bare_download_error_maps_to_502() -> None:
    DownloadError, _, _, _ = _ytdlp_errors()
    assert isinstance(map_ytdlp_error(DownloadError("boom")), DownloadFailedError)


def test_timeout_maps_to_504() -> None:
    assert isinstance(map_ytdlp_error(TimeoutError("slow")), NetworkError)


def test_self_referential_wrapper_does_not_loop() -> None:
    DownloadError, _, _, _ = _ytdlp_errors()
    exc = DownloadError("loop")
    exc.exc_info = (type(exc), exc, None)
    assert unwrap_ytdlp_error(exc) is exc


def test_unknown_error_keeps_its_message() -> None:
    mapped = map_ytdlp_error(RuntimeError("something specific went wrong"))
    assert isinstance(mapped, SaveMeError)
    assert "something specific" in mapped.message


# -- message sanitization --------------------------------------------------


def test_home_paths_are_stripped(tmp_path: Path) -> None:
    # Built from the platform's own anchor rather than a "/home/alice" literal:
    # on Windows that literal str()s back with backslashes, so the substring
    # replacement inside sanitize_message could never match the message text.
    home = Path(tmp_path.anchor) / "home" / "alice"
    msg = sanitize_message(f"failed reading {home / 'cookies.txt'}", home=home)
    assert str(home) not in msg
    assert f"~{os.sep}cookies.txt" in msg


def test_long_messages_are_truncated() -> None:
    assert len(sanitize_message("x" * 5000, home=Path("/home/alice"))) <= 500


def test_whitespace_is_collapsed() -> None:
    assert sanitize_message("a\n\n  b\tc", home=Path("/nope")) == "a b c"


def test_playlist_entries_get_1_based_indices(playlist_flat_info: dict) -> None:
    """The index is the only thing separating entries that share a URL."""
    result = normalize(playlist_flat_info, entry_limit=500)
    assert [e.playlist_index for e in result.playlist.entries] == [1, 2, 3]


def test_indices_follow_the_flattened_order(channel_nested_info: dict) -> None:
    result = normalize(channel_nested_info, entry_limit=500)
    assert [e.playlist_index for e in result.playlist.entries] == [1, 2, 3]


# -- yt-dlp float coercion at the extractor boundary -----------------------


def test_fractional_filesize_does_not_break_format_summaries() -> None:
    """Same defect class as the progress-hook 500, one endpoint over.

    Extractors set filesize_approx with parse_filesize() and
    float_or_none(..., invscale=1024**2), both of which return floats, straight
    into an `int | None` pydantic field. yt-dlp's own test expectation for the
    mlssoccer extractor is literally 255193528.83200002.
    """
    summaries = summarize_formats(
        [
            {
                "format_id": "mp4-1080",
                "ext": "mp4",
                "filesize_approx": 255193528.83200002,
                "filesize": 384729107.5,
            }
        ]
    )
    assert summaries[0].filesize_approx == 255193529
    assert summaries[0].filesize == 384729108


@pytest.mark.parametrize("junk", ["nonsense", float("nan"), float("inf")])
def test_unusable_filesize_becomes_none_not_an_error(junk) -> None:
    summaries = summarize_formats([{"format_id": "x", "filesize_approx": junk}])
    assert summaries[0].filesize_approx is None


def test_normalize_video_survives_a_fractional_filesize() -> None:
    """The real path: /api/extract 500s if this raises."""
    video = normalize_video(
        {
            "id": "v1",
            "title": "Fractional",
            "formats": [{"format_id": "f1", "filesize_approx": 12345.678}],
        },
        flat=False,
    )
    assert video.formats is not None
    assert video.formats[0].filesize_approx == 12346
