from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from saveme.config import (
    Settings,
    build_config,
    describe_path,
    load_overlay,
    save_overlay,
    validate_download_dir,
)
from saveme.errors import ConfigError
from saveme.formats import FormatPreset

skip_on_windows = pytest.mark.skipif(
    sys.platform == "win32",
    reason="chmod is a no-op and symlinks need admin/Developer Mode on Windows",
)
windows_only = pytest.mark.skipif(sys.platform != "win32", reason="Windows path semantics")

# Root bypasses permission bits, so a 0o500 directory is still writable and the
# assertion would be vacuous. The check itself still matters for normal users.
skip_as_root = pytest.mark.skipif(
    hasattr(os, "geteuid") and os.geteuid() == 0,
    reason="root ignores permission bits",
)


# -- validation ------------------------------------------------------------


def test_expands_tilde(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # expanduser() reads HOME on POSIX but USERPROFILE (then HOMEDRIVE +
    # HOMEPATH) on Windows, and it never consults Path.home(). Patching HOME
    # alone leaves "~" expanding to the real profile directory on Windows,
    # which is outside `root` and so raises instead of resolving.
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    resolved = validate_download_dir("~/media", root=tmp_path)
    assert resolved == (tmp_path / "media").resolve()
    assert resolved.is_dir()


def test_rejects_relative_path(tmp_path: Path) -> None:
    with pytest.raises(ConfigError) as exc:
        validate_download_dir("downloads", root=tmp_path)
    assert exc.value.code == "not_absolute"
    assert exc.value.status_code == 422


def test_rejects_empty_path(tmp_path: Path) -> None:
    with pytest.raises(ConfigError) as exc:
        validate_download_dir("   ", root=tmp_path)
    assert exc.value.code == "empty_path"


def test_normalizes_dotdot(tmp_path: Path) -> None:
    nested = tmp_path / "a" / "b"
    nested.mkdir(parents=True)
    resolved = validate_download_dir(str(nested / ".." / "c"), root=tmp_path)
    assert resolved == (tmp_path / "a" / "c").resolve()


def test_jail_rejects_paths_outside_root(tmp_path: Path) -> None:
    root = tmp_path / "root"
    root.mkdir()
    outside = tmp_path / "elsewhere"
    with pytest.raises(ConfigError) as exc:
        validate_download_dir(str(outside), root=root)
    assert exc.value.code == "outside_root"
    assert exc.value.status_code == 403


def test_jail_rejects_dotdot_escape(tmp_path: Path) -> None:
    root = tmp_path / "root"
    root.mkdir()
    with pytest.raises(ConfigError) as exc:
        validate_download_dir(str(root / ".." / "escaped"), root=root)
    assert exc.value.code == "outside_root"


@skip_on_windows
def test_jail_rejects_symlink_escaping_root(tmp_path: Path) -> None:
    root = tmp_path / "root"
    root.mkdir()
    target = tmp_path / "outside"
    target.mkdir()
    link = root / "link"
    link.symlink_to(target)
    with pytest.raises(ConfigError) as exc:
        validate_download_dir(str(link), root=root)
    assert exc.value.code == "outside_root"


def test_creates_missing_directory(tmp_path: Path) -> None:
    target = tmp_path / "deep" / "nested" / "dl"
    resolved = validate_download_dir(str(target), root=tmp_path)
    assert resolved.is_dir()


def test_rejects_file_instead_of_directory(tmp_path: Path) -> None:
    target = tmp_path / "afile"
    target.write_text("x")
    with pytest.raises(ConfigError) as exc:
        validate_download_dir(str(target), root=tmp_path)
    assert exc.value.code == "not_a_directory"


@skip_on_windows
@skip_as_root
def test_rejects_unwritable_directory(tmp_path: Path) -> None:
    """os.access lies often enough that the probe has to actually write."""
    target = tmp_path / "readonly"
    target.mkdir(mode=0o500)
    try:
        with pytest.raises(ConfigError) as exc:
            validate_download_dir(str(target), root=tmp_path)
        assert exc.value.code == "not_writable"
    finally:
        target.chmod(0o700)


@skip_on_windows
@skip_as_root
def test_rejects_creation_under_unwritable_parent(tmp_path: Path) -> None:
    parent = tmp_path / "locked"
    parent.mkdir(mode=0o500)
    try:
        with pytest.raises(ConfigError) as exc:
            validate_download_dir(str(parent / "child"), root=tmp_path)
        assert exc.value.code == "not_writable"
        assert not (parent / "child").exists()
    finally:
        parent.chmod(0o700)


@skip_on_windows
@skip_as_root
def test_bad_path_does_not_half_create_a_tree(tmp_path: Path) -> None:
    parent = tmp_path / "locked"
    parent.mkdir(mode=0o500)
    try:
        with pytest.raises(ConfigError):
            validate_download_dir(str(parent / "a" / "b" / "c"), root=tmp_path)
        assert list(parent.iterdir()) == []
    finally:
        parent.chmod(0o700)


@windows_only
def test_cross_drive_path_is_outside_root() -> None:
    """Windows has per-drive roots, so DOWNLOAD_ROOT=/ is not 'anywhere'."""
    with pytest.raises(ConfigError) as exc:
        validate_download_dir("D:\\media", root=Path("C:\\Users\\someone"))
    assert exc.value.code == "outside_root"


def test_validate_without_create_does_not_touch_disk(tmp_path: Path) -> None:
    target = tmp_path / "nope"
    resolved = validate_download_dir(str(target), root=tmp_path, create=False)
    assert resolved == target.resolve()
    assert not target.exists()


# -- describe_path ---------------------------------------------------------


def test_describe_path_reports_will_create(tmp_path: Path) -> None:
    result = describe_path(str(tmp_path / "new"), root=tmp_path)
    assert result["valid"] is True
    assert result["will_create"] is True
    assert result["exists"] is False


def test_describe_path_reports_failure_reason(tmp_path: Path) -> None:
    result = describe_path("relative/path", root=tmp_path)
    assert result["valid"] is False
    assert result["code"] == "not_absolute"
    assert result["error"]


# -- overlay and precedence ------------------------------------------------


def test_overlay_roundtrip_keeps_only_editable_keys(tmp_path: Path) -> None:
    path = tmp_path / "runtime.json"
    save_overlay(path, {"download_dir": str(tmp_path / "x"), "port": 9999})
    loaded = load_overlay(path)
    assert "download_dir" in loaded
    assert "port" not in loaded


def test_missing_overlay_is_empty(tmp_path: Path) -> None:
    assert load_overlay(tmp_path / "absent.json") == {}


def test_corrupt_overlay_is_ignored(tmp_path: Path) -> None:
    path = tmp_path / "runtime.json"
    path.write_text("{not json")
    assert load_overlay(path) == {}


def test_precedence_default_env_overlay(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    overlay_path = tmp_path / "runtime.json"
    monkeypatch.setenv("SAVEME_RUNTIME_CONFIG_PATH", str(overlay_path))
    monkeypatch.delenv("SAVEME_DOWNLOAD_DIR", raising=False)

    # 1. default
    state = build_config()
    assert state.source_of("download_dir") == "default"

    # 2. environment beats the default
    monkeypatch.setenv("SAVEME_DOWNLOAD_DIR", str(tmp_path / "from-env"))
    state = build_config()
    assert state.source_of("download_dir") == "env"
    assert state.settings.download_dir == (tmp_path / "from-env").resolve()

    # 3. overlay beats the environment -- otherwise clicking Save in the UI
    #    would silently do nothing for anyone who set the env var.
    save_overlay(overlay_path, {"download_dir": str(tmp_path / "from-ui")})
    state = build_config()
    assert state.source_of("download_dir") == "runtime"
    assert state.settings.download_dir == (tmp_path / "from-ui").resolve()


def test_explicit_override_beats_overlay(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A CLI flag is more immediate than a stored preference."""
    overlay_path = tmp_path / "runtime.json"
    monkeypatch.setenv("SAVEME_RUNTIME_CONFIG_PATH", str(overlay_path))
    save_overlay(overlay_path, {"download_dir": str(tmp_path / "from-ui")})
    state = build_config(download_dir=str(tmp_path / "from-cli"))
    assert state.settings.download_dir == (tmp_path / "from-cli").resolve()
    assert state.source_of("download_dir") == "env"


def test_invalid_overlay_does_not_brick_startup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    overlay_path = tmp_path / "runtime.json"
    monkeypatch.setenv("SAVEME_RUNTIME_CONFIG_PATH", str(overlay_path))
    save_overlay(overlay_path, {"default_preset": "not-a-real-preset"})
    state = build_config()
    assert state.settings.default_preset is FormatPreset.BEST
    assert state.source_of("default_preset") == "default"


def test_overlay_ignored_when_runtime_config_disabled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    overlay_path = tmp_path / "runtime.json"
    monkeypatch.setenv("SAVEME_RUNTIME_CONFIG_PATH", str(overlay_path))
    monkeypatch.setenv("SAVEME_ALLOW_RUNTIME_CONFIG", "false")
    save_overlay(overlay_path, {"default_preset": "720p"})
    state = build_config()
    assert state.settings.default_preset is FormatPreset.BEST


# -- settings --------------------------------------------------------------


def test_paths_are_expanded_and_resolved(tmp_path: Path) -> None:
    settings = Settings(download_dir=tmp_path / "a" / ".." / "b", download_root=tmp_path)
    assert settings.download_dir == (tmp_path / "b").resolve()


@pytest.mark.parametrize(
    ("host", "expected"), [("127.0.0.1", True), ("localhost", True), ("0.0.0.0", False)]
)
def test_loopback_detection(host: str, expected: bool) -> None:
    assert Settings(host=host).is_loopback is expected
