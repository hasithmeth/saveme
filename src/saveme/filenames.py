"""Validation for user-supplied filenames.

Every filename the app produces normally comes from yt-dlp's output template,
which runs yt-dlp's own `sanitize_filename` and honours `windowsfilenames`. A
name typed into the rename box bypasses all of that, so it needs its own gate.

Kept deliberately strict and deliberately dumb: reject rather than silently
rewrite, so the user finds out at the point of typing instead of discovering a
mangled name on disk later.
"""

from __future__ import annotations

import sys
from pathlib import Path

from .errors import SaveMeError

# Windows refuses these as a filename *stem*, with or without an extension, and
# it does so case-insensitively. Creating one is possible over the raw \\?\ API
# but nothing else can then open it.
WINDOWS_RESERVED = frozenset(
    {"CON", "PRN", "AUX", "NUL"}
    | {f"COM{i}" for i in range(1, 10)}
    | {f"LPT{i}" for i in range(1, 10)}
)

# ext4 and APFS cap a single path component at 255 *bytes*, not characters --
# the same reasoning behind the `.200B` truncation in the output template.
MAX_NAME_BYTES = 255

# Illegal on Windows, and `windowsfilenames` normally strips them for us.
WINDOWS_ILLEGAL = set('<>:"/\\|?*')


class InvalidFilenameError(SaveMeError):
    status_code = 422
    code = "invalid_filename"


def sanitize_stem(raw: str, *, extension: str = "") -> str:
    """Validate a user-supplied filename stem and return it unchanged.

    `extension` is the suffix that will be appended (including the dot); it is
    counted against the byte budget but never taken from the user, so a rename
    cannot turn an .mp4 into a .exe.

    Raises InvalidFilenameError with a message the UI can show verbatim.
    """
    if raw is None:
        raise InvalidFilenameError("A filename is required.")

    name = raw.strip()
    if not name:
        raise InvalidFilenameError("The filename cannot be empty.")

    if "\x00" in name:
        raise InvalidFilenameError("The filename cannot contain a null byte.")

    if any(ord(ch) < 32 or ord(ch) == 127 for ch in name):
        raise InvalidFilenameError("The filename cannot contain control characters.")

    # The single check that matters most: `Path(name).name == name` is false for
    # anything containing a separator, for "..", and for "." -- so it catches
    # traversal without needing to enumerate the ways of spelling it.
    if Path(name).name != name:
        raise InvalidFilenameError(
            "The filename cannot contain a path. Use a plain name, without / or \\."
        )

    # Path(...).name is separator-aware only for the *current* platform, so a
    # backslash sails through on POSIX and would then be a separator on Windows.
    if illegal := (WINDOWS_ILLEGAL & set(name)):
        shown = " ".join(sorted(illegal))
        raise InvalidFilenameError(f"The filename cannot contain: {shown}")

    if name in {".", ".."}:
        raise InvalidFilenameError("That is not a filename.")

    # Windows silently strips these, which turns "name." into "name" and can
    # collide with a file that already exists.
    if name != name.rstrip(". "):
        raise InvalidFilenameError("The filename cannot end with a dot or a space.")

    stem = name.split(".", 1)[0].upper()
    if stem in WINDOWS_RESERVED:
        raise InvalidFilenameError(
            f"{name!r} uses a name Windows reserves for a device. Pick another."
        )

    budget = MAX_NAME_BYTES - len(extension.encode("utf-8"))
    if len(name.encode("utf-8")) > budget:
        raise InvalidFilenameError(
            f"The filename is too long. Keep it under {budget} bytes "
            "(non-ASCII characters count for more than one)."
        )

    return name


def target_for(current: Path, new_stem: str) -> Path:
    """Where a rename should land, keeping the directory and the extension.

    The extension is taken from the existing file, never from user input.
    """
    extension = current.suffix
    stem = sanitize_stem(new_stem, extension=extension)
    return current.parent / f"{stem}{extension}"


def is_case_only_change(current: Path, target: Path) -> bool:
    """True when the two differ only by case.

    macOS and Windows default to case-insensitive filesystems, where such a
    rename is a no-op collision rather than a real conflict -- so the
    "target already exists" check has to let it through.
    """
    if current == target:
        return True
    if sys.platform not in {"darwin", "win32"}:
        return False
    return str(current).lower() == str(target).lower()
