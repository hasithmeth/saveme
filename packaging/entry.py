"""PyInstaller entry point.

`[project.scripts] saveme = "saveme.cli:main"` is an entry-point *string*, and
PyInstaller needs a real file to analyse. Keeping the shim here rather than
reusing `src/saveme/__main__.py` keeps the packaging concern out of the
importable package and makes it obvious which file the bootloader runs.
"""

from __future__ import annotations

import multiprocessing
import sys


def run() -> int:
    # Must be the first thing in a frozen process on Windows: without it a
    # spawned child re-runs the whole program instead of the worker function.
    multiprocessing.freeze_support()

    from saveme.cli import main

    return main()


if __name__ == "__main__":
    sys.exit(run())
