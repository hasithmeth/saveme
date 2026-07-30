from __future__ import annotations

import shutil
import sys
from pathlib import Path

import pytest

from saveme import system
from saveme.config import Settings
from saveme.resources import exe_name
from saveme.system import FROZEN_HINT, detect_ffmpeg


@pytest.fixture
def stub_probe(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every candidate is normally verified by executing it; the fixtures here
    are empty files, so report a version for anything."""
    monkeypatch.setattr(system, "_probe_version", lambda binary: "8.1-static")


def make_binary(directory: Path, stem: str) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / exe_name(stem)
    path.write_bytes(b"")
    # shutil.which tests os.access(X_OK), so a 0644 file is invisible to it.
    # This is why fetch_ffmpeg.py chmods, and why the spec ships the binaries
    # through `binaries=` (which preserves mode) rather than `datas=`.
    path.chmod(0o755)
    return path


# -- the frozen candidate --------------------------------------------------


def test_frozen_ffmpeg_is_found(frozen, settings: Settings, stub_probe) -> None:
    binary = make_binary(frozen.bundle_ffmpeg, "ffmpeg")
    info = detect_ffmpeg(settings)
    assert info.available is True
    assert info.source == "frozen"
    assert info.path == str(binary)


def test_frozen_beats_path(
    frozen, settings: Settings, stub_probe, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The bundled binary is the exact build this release was tested with, so
    it should win over whatever happens to be installed on the machine."""
    make_binary(frozen.bundle_ffmpeg, "ffmpeg")
    monkeypatch.setattr(shutil, "which", lambda stem, path=None: "/usr/bin/ffmpeg")
    info = detect_ffmpeg(settings)
    assert info.source == "frozen"


def test_configured_beats_frozen(
    frozen, settings: Settings, stub_probe, tmp_path: Path
) -> None:
    """SAVEME_FFMPEG_LOCATION is an explicit instruction and must still win."""
    make_binary(frozen.bundle_ffmpeg, "ffmpeg")
    chosen = make_binary(tmp_path / "custom", "ffmpeg")
    settings.ffmpeg_location = chosen
    info = detect_ffmpeg(settings)
    assert info.source == "configured"
    assert info.path == str(chosen)


def test_no_frozen_candidate_when_not_frozen(
    settings: Settings, stub_probe, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """_MEIPASS set without sys.frozen is a nonsense state, but the guard is
    what stops a stray env var changing behaviour in a source checkout."""
    meipass = tmp_path / "_internal"
    make_binary(meipass / "ffmpeg", "ffmpeg")
    monkeypatch.setattr(sys, "_MEIPASS", str(meipass), raising=False)
    monkeypatch.setattr(shutil, "which", lambda stem, path=None: None)
    info = detect_ffmpeg(settings)
    assert info.source != "frozen"


def test_ffprobe_found_beside_the_frozen_ffmpeg(
    frozen, settings: Settings, stub_probe, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_binary(frozen.bundle_ffmpeg, "ffmpeg")
    make_binary(frozen.bundle_ffmpeg, "ffprobe")
    monkeypatch.setattr(shutil, "which", shutil.which)  # keep the real one
    info = detect_ffmpeg(settings)
    assert info.has_ffprobe is True


def test_missing_everything_reports_missing(
    settings: Settings, stub_probe, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(shutil, "which", lambda stem, path=None: None)
    monkeypatch.setitem(sys.modules, "imageio_ffmpeg", None)
    info = detect_ffmpeg(settings)
    assert info.available is False
    assert info.source == "missing"


# -- install hints ---------------------------------------------------------


def test_frozen_hint_never_mentions_uv(frozen, settings: Settings) -> None:
    """A packaged user has no uv and no source tree; that string in a shipped
    binary is the actual bug this guards."""
    hint = system._install_hint()
    assert hint == FROZEN_HINT
    assert "uv sync" not in hint
    assert "extracted incompletely" in hint


def test_source_hint_is_platform_specific() -> None:
    assert "uv sync" in system.FALLBACK_HINT
    assert system._install_hint() in {*system.INSTALL_HINTS.values(), system.FALLBACK_HINT}


# -- subprocess flags ------------------------------------------------------


def test_probe_passes_creationflags_on_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, object] = {}

    class Result:
        stdout = "ffmpeg version 8.1 Copyright (c)"
        stderr = ""

    def fake_run(cmd, **kwargs):
        seen.update(kwargs)
        return Result()

    monkeypatch.setattr(system.subprocess, "run", fake_run)
    monkeypatch.setattr("saveme.resources.SUBPROCESS_FLAGS", 0x08000000)
    assert system._probe_version(Path("ffmpeg")) == "8.1"
    assert seen["creationflags"] == 0x08000000


def test_probe_omits_creationflags_elsewhere(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, object] = {}

    class Result:
        stdout = "ffmpeg version 8.1 Copyright (c)"
        stderr = ""

    def fake_run(cmd, **kwargs):
        seen.update(kwargs)
        return Result()

    monkeypatch.setattr(system.subprocess, "run", fake_run)
    monkeypatch.setattr("saveme.resources.SUBPROCESS_FLAGS", 0)
    system._probe_version(Path("ffmpeg"))
    assert "creationflags" not in seen


# -- macOS PATH ------------------------------------------------------------


def test_which_falls_back_to_homebrew_on_darwin(monkeypatch: pytest.MonkeyPatch) -> None:
    """Launched from Finder, PATH excludes /opt/homebrew/bin entirely."""
    calls: list[str | None] = []

    def fake_which(stem: str, path: str | None = None) -> str | None:
        calls.append(path)
        return "/opt/homebrew/bin/ffmpeg" if path else None

    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(system.shutil, "which", fake_which)
    assert system._which("ffmpeg") == "/opt/homebrew/bin/ffmpeg"
    assert calls[0] is None
    assert "/opt/homebrew/bin" in (calls[1] or "")


def test_which_does_not_fall_back_off_darwin(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str | None] = []

    def fake_which(stem: str, path: str | None = None) -> str | None:
        calls.append(path)
        return None

    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(system.shutil, "which", fake_which)
    assert system._which("ffmpeg") is None
    assert calls == [None]
