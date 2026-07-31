"""Layout and process differences between a source checkout and a frozen build.

PyInstaller's onedir build puts the Python payload in `sys._MEIPASS` (an
`_internal/` directory beside the launcher), and very little about that process
resembles a normal interpreter: `importlib.resources` has no real directory to
hand out, the working directory is wherever Finder or Explorer happened to be,
and a windowed build starts with `sys.stdout` set to None.

Every place that cares routes through this module, so there is exactly one thing
to reason about — and exactly one thing to fake in tests.

Imports stdlib only, so `config` can use it without an import cycle.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

# Subdirectory (inside the bundle, or beside the launcher) holding ffmpeg/ffprobe.
FFMPEG_SUBDIR = "ffmpeg"


def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def bundle_dir() -> Path | None:
    """Where PyInstaller unpacked the payload, or None outside a frozen build."""
    meipass = getattr(sys, "_MEIPASS", None)
    return Path(meipass) if meipass else None


def app_dir() -> Path | None:
    """The directory the *user* sees — the one holding the launcher.

    onedir     -> dist/saveme/            (sibling of _internal/)
    macOS .app -> saveme.app/Contents/MacOS/
    """
    if not is_frozen():
        return None
    return Path(sys.executable).resolve().parent


def exe_name(stem: str) -> str:
    return f"{stem}.exe" if sys.platform == "win32" else stem


def static_dir() -> Path:
    """Directory holding index.html / app.js / style.css.

    Starlette's StaticFiles does a real `os.stat` on this and raises if it is
    not a live directory, so an importlib.resources Traversable pointing inside
    an archive would not do even if we had one.
    """
    if (bundle := bundle_dir()) is not None:
        return bundle / "saveme" / "static"

    import importlib.resources

    return Path(str(importlib.resources.files("saveme") / "static"))


def bundled_tool_dirs() -> list[Path]:
    """Candidate directories for binaries shipped with the app, best first.

    Two of them, deliberately:
      1. beside the launcher — lets a user drop their own ffmpeg in without
         editing any config, and is the escape hatch if bundling the binary
         inside the payload ever misbehaves;
      2. inside the PyInstaller payload — what the spec's `binaries=` produces.
    """
    dirs: list[Path] = []
    if (app := app_dir()) is not None:
        dirs.append(app / FFMPEG_SUBDIR)
    if (bundle := bundle_dir()) is not None:
        dirs.append(bundle / FFMPEG_SUBDIR)
    return [d for d in dirs if d.is_dir()]


def bundled_binary(stem: str) -> Path | None:
    for directory in bundled_tool_dirs():
        candidate = directory / exe_name(stem)
        if candidate.is_file():
            return candidate
    return None


# --------------------------------------------------------------------------
# Subprocess flags
# --------------------------------------------------------------------------

# A windowed Windows build has no console of its own, so every subprocess it
# spawns creates one — a black window flashing on screen for each ffmpeg probe
# and for every ffmpeg yt-dlp runs. This suppresses it. Windows-only; passing it
# anywhere else raises.
_CREATE_NO_WINDOW = 0x08000000
SUBPROCESS_FLAGS = (
    getattr(subprocess, "CREATE_NO_WINDOW", _CREATE_NO_WINDOW) if sys.platform == "win32" else 0
)


def subprocess_kwargs() -> dict[str, int]:
    return {"creationflags": SUBPROCESS_FLAGS} if SUBPROCESS_FLAGS else {}


# --------------------------------------------------------------------------
# Standard streams and logging destination
# --------------------------------------------------------------------------


def ensure_stdio() -> None:
    """Guarantee stdin/stdout/stderr are file objects rather than None.

    A windowed build starts with all three set to None. `print(file=sys.stderr)`
    then raises AttributeError, logging's StreamHandler fails on its first
    record, and argparse's --help/--version die inside `parser.exit()`. Point
    them at the null device; `log_file()` is where output actually belongs.
    """
    if sys.stdin is None:
        sys.stdin = open(os.devnull, encoding="utf-8")  # noqa: SIM115
    for name in ("stdout", "stderr"):
        if getattr(sys, name, None) is None:
            setattr(sys, name, open(os.devnull, "w", encoding="utf-8"))  # noqa: SIM115


def log_file() -> Path | None:
    """Where a packaged build writes its log; None when running from source.

    Someone whose double-clicked app closed instantly has nowhere else to look.
    """
    if not is_frozen():
        return None
    if sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA") or "~/AppData/Local").expanduser()
    elif sys.platform == "darwin":
        base = Path("~/Library/Logs").expanduser()
    else:
        base = Path(os.environ.get("XDG_STATE_HOME") or "~/.local/state").expanduser()
    return base / "saveme" / "saveme.log"


# --------------------------------------------------------------------------
# .env discovery
# --------------------------------------------------------------------------


def env_files() -> tuple[str, ...]:
    """`.env` paths for pydantic-settings, lowest precedence first.

    pydantic-settings resolves a relative `env_file` against the working
    directory. A double-clicked app inherits `/` on macOS and
    `C:\\Windows\\System32` on Windows, so the CWD lookup that works for
    `uv run saveme` silently reads nothing. Look beside the launcher too.

    Order matters: the source reads the list front to back and later files
    override earlier ones, so CWD stays last and running the binary from a
    project directory still wins. Missing paths are skipped silently.
    """
    paths: list[Path] = []
    if (app := app_dir()) is not None:
        paths.append(app / ".env")
    paths.append(Path(".env"))
    return tuple(str(p) for p in paths)
