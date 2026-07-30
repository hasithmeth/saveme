# saveme PyInstaller build recipe.
#
#     uv run pyinstaller packaging/saveme.spec --noconfirm --clean
#
# Every platform difference is decided here rather than on the command line, so
# a local build and a CI build cannot drift apart.
#
# Prerequisite: packaging/ffmpeg/ must already hold the ffmpeg + ffprobe pair.
#     python packaging/fetch_ffmpeg.py --target <target>

import os
import platform
import re
import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_submodules
from yt_dlp.__pyinstaller import get_hook_dirs as ytdlp_hook_dirs

# SPECPATH is the directory holding this spec; PyInstaller injects it.
ROOT = Path(SPECPATH).resolve().parent  # noqa: F821
SRC = ROOT / "src"
FFMPEG_DIR = ROOT / "packaging" / "ffmpeg"
ICON_DIR = ROOT / "packaging" / "icons"

IS_WIN = sys.platform == "win32"
IS_MAC = sys.platform == "darwin"

APP_NAME = "saveme"
VERSION = re.search(
    r'^__version__\s*=\s*"([^"]+)"',
    (SRC / "saveme" / "__init__.py").read_text(encoding="utf-8"),
    re.M,
).group(1)

print(f"[saveme.spec] building {APP_NAME} {VERSION} for {sys.platform} from {ROOT}")

# --------------------------------------------------------------------------
# Data
# --------------------------------------------------------------------------
datas = [
    # Starlette's StaticFiles does a real os.stat, so these have to be
    # extracted files inside _MEIPASS, not entries in the PYZ.
    (str(SRC / "saveme" / "static"), "saveme/static"),
]

# TLS trust store. yt-dlp's own hook lists certifi as a hidden *import* but does
# not collect cacert.pem, so without this every HTTPS request fails when frozen.
datas += collect_data_files("certifi")

# --------------------------------------------------------------------------
# Binaries — ffmpeg + ffprobe
# --------------------------------------------------------------------------
binaries = []
for stem in ("ffmpeg", "ffprobe"):
    exe = FFMPEG_DIR / (f"{stem}.exe" if IS_WIN else stem)
    if not exe.is_file():
        raise SystemExit(
            f"\n{exe} is missing. Fetch the pinned binaries first:\n"
            f"  python packaging/fetch_ffmpeg.py --target <target>\n"
        )
    # `binaries`, not `datas`: it preserves the source file's mode, so the exec
    # bit survives into the archive. They land in _MEIPASS/ffmpeg/, which
    # saveme.resources.bundled_tool_dirs() looks in.
    binaries.append((str(exe), "ffmpeg"))

# --------------------------------------------------------------------------
# Hidden imports
# --------------------------------------------------------------------------
hiddenimports = [
    # uvicorn picks its event loop and protocol implementations with runtime
    # imports the bytecode scanner cannot see. Collecting the whole package is
    # cheaper to maintain than a hand-written list that goes stale each release.
    *collect_submodules("uvicorn"),
    # ~1800 extractors, resolved by name through lazy_extractors/_extractors.
    *collect_submodules("yt_dlp.extractor"),
    *collect_submodules("yt_dlp.postprocessor"),
    *collect_submodules("pydantic"),
    "pydantic_core",
    "encodings.idna",
]
if IS_WIN:
    # uvloop has no Windows wheel at all; uvicorn.loops.auto guards the import
    # with try/except ImportError, so dropping it is safe.
    hiddenimports = [m for m in hiddenimports if "uvloop" not in m]

# --------------------------------------------------------------------------
# Excludes — dev dependencies that are in the venv and would otherwise be
# dragged in by an incidental import.
# --------------------------------------------------------------------------
excludes = [
    "tkinter",
    "pytest",
    "_pytest",
    "pluggy",
    "iniconfig",
    "playwright",
    "pyee",
    "greenlet",
    # 77 MB of wheel-bundled ffmpeg, superseded by the pinned pair above.
    "imageio_ffmpeg",
    # The --reload backend; --reload is refused in a frozen build.
    "watchfiles",
    "ruff",
    "pygments",
    "setuptools",
    "pip",
    "wheel",
    "IPython",
    "numpy",
    "matplotlib",
    "PIL",
    # Other people's downloaders and yt-dlp's own build scripts.
    "youtube_dl",
    "youtube_dlc",
    "ytdlp_plugins",
    "devscripts",
    "bundle",
]
if IS_WIN:
    excludes.append("uvloop")

a = Analysis(  # noqa: F821
    [str(ROOT / "packaging" / "entry.py")],
    pathex=[str(SRC)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    # yt-dlp ships its own hook: Cryptodome, the _legacy compat shims,
    # collect_submodules for websockets/requests/urllib3, plus curl_cffi's
    # cacert.pem and the yt_dlp_ejs JavaScript. Never hand-maintain this.
    hookspath=list(ytdlp_hook_dirs()),
    hooksconfig={},
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
    optimize=0,
)

pyz = PYZ(a.pure)  # noqa: F821

if IS_WIN:
    icon = ICON_DIR / "saveme.ico"
elif IS_MAC:
    icon = ICON_DIR / "saveme.icns"
else:
    icon = None
icon = str(icon) if icon and icon.is_file() else None

# On macOS this makes PyInstaller assert that every collected binary matches the
# target architecture, which usefully catches an Intel ffmpeg landing in the
# arm64 build.
target_arch = platform.machine() if IS_MAC else None

exe = EXE(  # noqa: F821
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,  # onedir
    name=APP_NAME,
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    # UPX is off deliberately: it invalidates macOS code signatures and is one
    # of the strongest heuristics Windows Defender uses on unsigned binaries.
    upx=False,
    # A double-clicked Windows build must not leave a console window sitting
    # behind the browser. resources.ensure_stdio() and cli._alert() handle the
    # consequences. Linux keeps its console; on macOS the shipped artifact is a
    # .app, where this setting is irrelevant.
    console=not IS_WIN,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=target_arch,
    # Empty string -> None, so an unset secret means "ad-hoc sign later".
    codesign_identity=(os.environ.get("MACOS_SIGN_IDENTITY") or None),
    entitlements_file=(
        str(ROOT / "packaging" / "entitlements.plist")
        if IS_MAC and os.environ.get("MACOS_SIGN_IDENTITY")
        else None
    ),
    icon=icon,
)

coll = COLLECT(  # noqa: F821
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name=APP_NAME,
)

if IS_MAC:
    app = BUNDLE(  # noqa: F821
        coll,
        name=f"{APP_NAME}.app",
        icon=icon,
        bundle_identifier="net.saveme.app",
        version=VERSION,
        info_plist={
            "CFBundleShortVersionString": VERSION,
            "CFBundleVersion": VERSION,
            "NSHighResolutionCapable": True,
            "LSMinimumSystemVersion": "11.0",
            # saveme's entire UI is the browser tab it opens; it never creates
            # an AppKit event loop. Without this macOS shows a dock tile for a
            # process that answers no events, which looks hung and whose Quit
            # menu does nothing.
            "LSUIElement": True,
            # The download directory defaults to ~/Downloads, which macOS 13+
            # gates behind TCC. Without a usage string the prompt is unlabelled
            # -- and config._write_probe runs at startup, so a denial kills the
            # app at boot rather than degrading.
            "NSDownloadsFolderUsageDescription": (
                "saveme saves the videos you download to your Downloads folder."
            ),
        },
    )
