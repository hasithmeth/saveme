from __future__ import annotations

import sys
from pathlib import Path

import pytest

from saveme import resources
from saveme.resources import (
    app_dir,
    bundle_dir,
    bundled_binary,
    bundled_tool_dirs,
    ensure_stdio,
    env_files,
    exe_name,
    is_frozen,
    log_file,
    static_dir,
    subprocess_kwargs,
)

# -- unfrozen (a normal source checkout) -----------------------------------


def test_source_checkout_reports_not_frozen() -> None:
    assert is_frozen() is False
    assert bundle_dir() is None
    assert app_dir() is None
    assert log_file() is None
    assert bundled_tool_dirs() == []
    assert bundled_binary("ffmpeg") is None


def test_static_dir_from_source_has_the_ui() -> None:
    directory = static_dir()
    assert directory.is_dir()
    assert {p.name for p in directory.iterdir()} >= {"index.html", "app.js", "style.css"}


def test_env_files_from_source_is_cwd_only() -> None:
    assert env_files() == (".env",)


# -- frozen ----------------------------------------------------------------


def test_frozen_reports_bundle_and_app_dirs(frozen) -> None:
    assert is_frozen() is True
    assert bundle_dir() == frozen.internal
    assert app_dir() == frozen.app_dir


def test_static_dir_when_frozen_points_into_the_payload(frozen) -> None:
    directory = static_dir()
    assert directory == frozen.static
    assert (directory / "index.html").is_file()


def test_env_files_when_frozen_puts_cwd_last(frozen) -> None:
    """Later files override earlier ones in pydantic-settings, so the app-dir
    .env is the baseline and a .env in the working directory still wins."""
    files = env_files()
    assert files == (str(frozen.app_dir / ".env"), ".env")


def test_log_file_when_frozen_is_absolute(frozen) -> None:
    path = log_file()
    assert path is not None
    assert path.is_absolute()
    assert path.name == "saveme.log"
    path.parent.mkdir(parents=True, exist_ok=True)  # must be creatable
    assert path.parent.is_dir()


# -- bundled binary discovery ---------------------------------------------


def test_only_existing_tool_dirs_are_returned(frozen) -> None:
    assert bundled_tool_dirs() == [frozen.bundle_ffmpeg]
    frozen.app_ffmpeg.mkdir(parents=True)
    assert bundled_tool_dirs() == [frozen.app_ffmpeg, frozen.bundle_ffmpeg]


def test_binary_beside_the_launcher_wins(frozen) -> None:
    """Lets a user drop in their own ffmpeg, and is the escape hatch if
    embedding the binary in the payload ever misbehaves."""
    name = exe_name("ffmpeg")
    inner = frozen.bundle_ffmpeg / name
    inner.write_bytes(b"")
    assert bundled_binary("ffmpeg") == inner

    frozen.app_ffmpeg.mkdir(parents=True)
    outer = frozen.app_ffmpeg / name
    outer.write_bytes(b"")
    assert bundled_binary("ffmpeg") == outer


def test_missing_binary_is_none(frozen) -> None:
    assert bundled_binary("ffprobe") is None


@pytest.mark.parametrize(
    ("platform", "expected"), [("win32", "ffmpeg.exe"), ("linux", "ffmpeg"), ("darwin", "ffmpeg")]
)
def test_exe_name_per_platform(
    monkeypatch: pytest.MonkeyPatch, platform: str, expected: str
) -> None:
    monkeypatch.setattr(sys, "platform", platform)
    assert exe_name("ffmpeg") == expected


# -- subprocess flags ------------------------------------------------------


def test_subprocess_kwargs_are_empty_off_windows() -> None:
    if sys.platform == "win32":  # pragma: no cover - the suite runs on Linux
        assert subprocess_kwargs() == {"creationflags": resources.SUBPROCESS_FLAGS}
    else:
        assert resources.SUBPROCESS_FLAGS == 0
        assert subprocess_kwargs() == {}


def test_subprocess_kwargs_follow_the_flag(monkeypatch: pytest.MonkeyPatch) -> None:
    """The win32 branch is set at import time, so drive the value directly
    rather than reloading the module."""
    monkeypatch.setattr(resources, "SUBPROCESS_FLAGS", 0x08000000)
    assert subprocess_kwargs() == {"creationflags": 0x08000000}


# -- stdio -----------------------------------------------------------------


def test_ensure_stdio_replaces_none_streams(monkeypatch: pytest.MonkeyPatch) -> None:
    """A windowed build starts with all three set to None, and `print` to a
    None stderr raises AttributeError."""
    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(sys, "stderr", None)
    monkeypatch.setattr(sys, "stdin", None)

    ensure_stdio()

    assert sys.stdout is not None
    assert sys.stderr is not None
    assert sys.stdin is not None
    print("this must not raise", file=sys.stderr)
    sys.stderr.flush()


def test_ensure_stdio_leaves_real_streams_alone(capsys: pytest.CaptureFixture[str]) -> None:
    before = sys.stdout
    ensure_stdio()
    assert sys.stdout is before


def test_resources_imports_no_saveme_modules() -> None:
    """config.py imports this module; anything heavier here would be a cycle."""
    source = Path(resources.__file__).read_text(encoding="utf-8")
    assert "from ." not in source
    assert "from saveme" not in source
