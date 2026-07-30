from __future__ import annotations

import sys
from pathlib import Path

import pytest

from saveme.filenames import (
    MAX_NAME_BYTES,
    InvalidFilenameError,
    is_case_only_change,
    sanitize_stem,
    target_for,
)

# -- accepted --------------------------------------------------------------


@pytest.mark.parametrize(
    "name",
    [
        "Simple name",
        "with-dashes_and_underscores",
        "dots.in.the.middle",
        "Ünïcödé accents",
        "日本語のファイル名",
        "emoji 🎬 clip",
        "(brackets) [square] {curly}",
        "number 2",
        "CONSOLE",  # only the exact reserved stem is refused
        "COM10",  # COM1-9 are reserved; COM10 is not
        "a" * 200,
    ],
)
def test_reasonable_names_are_accepted(name: str) -> None:
    assert sanitize_stem(name) == name


def test_surrounding_whitespace_is_trimmed() -> None:
    assert sanitize_stem("  padded  ") == "padded"


# -- rejected --------------------------------------------------------------


@pytest.mark.parametrize("name", ["", "   ", "\t\n"])
def test_empty_is_rejected(name: str) -> None:
    with pytest.raises(InvalidFilenameError, match="cannot be empty"):
        sanitize_stem(name)


@pytest.mark.parametrize(
    "name",
    [
        "../escape",
        "../../etc/passwd",
        "sub/dir",
        "/absolute",
        "trailing/",
        "back\\slash",
        "..\\..\\windows",
    ],
)
def test_paths_and_traversal_are_rejected(name: str) -> None:
    """The whole point: a rename must not be able to write outside the folder."""
    with pytest.raises(InvalidFilenameError):
        sanitize_stem(name)


@pytest.mark.parametrize("name", [".", ".."])
def test_dot_names_are_rejected(name: str) -> None:
    with pytest.raises(InvalidFilenameError):
        sanitize_stem(name)


def test_null_byte_is_rejected() -> None:
    with pytest.raises(InvalidFilenameError, match="null byte"):
        sanitize_stem("nul\x00byte")


@pytest.mark.parametrize("name", ["bell\x07", "newline\nhere", "tab\there", "del\x7f"])
def test_control_characters_are_rejected(name: str) -> None:
    with pytest.raises(InvalidFilenameError, match="control characters"):
        sanitize_stem(name)


@pytest.mark.parametrize("char", list('<>:"|?*'))
def test_windows_illegal_characters_are_rejected(char: str) -> None:
    """Rejected on every platform, not just Windows: the download folder may be
    on a share, and the archive may be moved."""
    with pytest.raises(InvalidFilenameError, match="cannot contain"):
        sanitize_stem(f"name{char}here")


@pytest.mark.parametrize("name", ["CON", "con", "PRN", "aux", "NUL", "COM1", "lpt9", "CON.mp4"])
def test_windows_reserved_names_are_rejected(name: str) -> None:
    with pytest.raises(InvalidFilenameError, match="reserves"):
        sanitize_stem(name)


@pytest.mark.parametrize("name", ["trailing.", "trailing. ", "dots..."])
def test_trailing_dot_is_rejected(name: str) -> None:
    """Windows strips a trailing dot silently, which can collide with an
    existing file. Rejecting is better than quietly renaming to something else."""
    with pytest.raises(InvalidFilenameError, match="dot or a space"):
        sanitize_stem(name)


def test_a_merely_trailing_space_is_trimmed_not_rejected() -> None:
    """Surrounding whitespace is almost always a paste artefact, so trimming it
    is friendlier than an error — unlike a dot, which looks deliberate."""
    assert sanitize_stem("trailing ") == "trailing"


# -- byte budget -----------------------------------------------------------


def test_length_is_measured_in_bytes_not_characters() -> None:
    """255 characters of CJK is 765 bytes and overflows ext4/APFS."""
    cjk = "日" * 100  # 300 bytes
    assert len(cjk) < MAX_NAME_BYTES
    with pytest.raises(InvalidFilenameError, match="too long"):
        sanitize_stem(cjk)


def test_extension_counts_against_the_budget() -> None:
    name = "a" * 252
    assert sanitize_stem(name, extension="") == name
    with pytest.raises(InvalidFilenameError, match="too long"):
        sanitize_stem(name, extension=".mp4")


def test_a_name_that_just_fits_is_accepted() -> None:
    name = "a" * (MAX_NAME_BYTES - len(".mp4"))
    assert sanitize_stem(name, extension=".mp4") == name


# -- target_for ------------------------------------------------------------


def test_target_keeps_directory_and_extension() -> None:
    current = Path("/downloads/Playlist/001 - Old Name [abc].mp4")
    assert target_for(current, "New Name") == Path("/downloads/Playlist/New Name.mp4")


def test_extension_comes_from_the_file_not_the_input() -> None:
    """A rename must not be able to turn an .mp4 into an .exe."""
    current = Path("/downloads/clip.mp4")
    assert target_for(current, "payload.exe") == Path("/downloads/payload.exe.mp4")


def test_target_of_an_extensionless_file() -> None:
    assert target_for(Path("/downloads/noext"), "renamed") == Path("/downloads/renamed")


def test_target_rejects_traversal() -> None:
    with pytest.raises(InvalidFilenameError):
        target_for(Path("/downloads/clip.mp4"), "../../escape")


# -- case-only renames -----------------------------------------------------


def test_identical_paths_count_as_case_only() -> None:
    p = Path("/downloads/clip.mp4")
    assert is_case_only_change(p, p) is True


@pytest.mark.skipif(sys.platform not in {"darwin", "win32"}, reason="case-insensitive FS only")
def test_case_only_change_detected_on_case_insensitive_platforms() -> None:
    assert is_case_only_change(Path("/d/Clip.mp4"), Path("/d/clip.mp4")) is True


@pytest.mark.skipif(sys.platform in {"darwin", "win32"}, reason="case-sensitive FS only")
def test_case_differs_is_a_real_change_on_linux() -> None:
    assert is_case_only_change(Path("/d/Clip.mp4"), Path("/d/clip.mp4")) is False


def test_different_names_are_never_case_only() -> None:
    assert is_case_only_change(Path("/d/a.mp4"), Path("/d/b.mp4")) is False
