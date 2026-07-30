"""Type coercion at the boundary with yt-dlp.

yt-dlp's info and progress dicts are loosely typed: several fields it documents
as ints arrive as floats in practice. Our own models are strict, so the
conversion has to happen where the loose data enters — not where it is
serialized, which is late, misattributed, and (for anything cached on a
long-lived object) permanent.

A leaf module on purpose: both `downloader` and `extractor` need it, and having
one import the other would be an odd dependency edge for one function.
"""

from __future__ import annotations

from typing import Any


def as_int(value: Any) -> int | None:
    """Coerce a yt-dlp number to an int, or None if it isn't one.

    Known float sources despite int-ish documentation:

    - `total_bytes_estimate` — a fragment-count extrapolation
      (`yt_dlp/downloader/fragment.py`)
    - `eta` — an exponentially smoothed average (`yt_dlp/utils/progress.py`)
    - `filesize_approx` — extractors set it with `parse_filesize()` and
      `float_or_none(..., invscale=1024**2)`, which return floats. yt-dlp's own
      test expectation for the mlssoccer extractor is `255193528.83200002`.

    Returning None for junk rather than raising matters: this runs inside
    yt-dlp progress hooks, where an exception aborts the download.
    """
    if value is None:
        return None
    try:
        return round(value)
    except (TypeError, ValueError, OverflowError):
        # Non-numeric, NaN, or infinity: report "unknown" rather than crash.
        return None
