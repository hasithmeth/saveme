from __future__ import annotations

import errno
import sys
from pathlib import Path

import pytest

from saveme import cli


@pytest.fixture
def fake_uvicorn(monkeypatch: pytest.MonkeyPatch):
    """Capture what uvicorn was handed instead of binding a port.

    There are two entry points to stub. `--reload` still goes through
    uvicorn.run with an import string, but the normal path builds a Server
    itself, because the Quit button and the idle watchdog both need something
    to set `should_exit` on.
    """
    import uvicorn

    calls: list[tuple[object, dict]] = []

    def run(app, **kwargs):
        calls.append((app, kwargs))

    def server_run(self, *args, **kwargs) -> None:
        calls.append((self.config.app, {"host": self.config.host, "port": self.config.port}))

    monkeypatch.setattr(uvicorn, "run", run)
    monkeypatch.setattr(uvicorn.Server, "run", server_run)
    return calls


def break_server_run(monkeypatch: pytest.MonkeyPatch, exc: BaseException) -> None:
    """Make the non-reload path fail the way uvicorn would."""
    import uvicorn

    def boom(self, *args, **kwargs):
        raise exc

    monkeypatch.setattr(uvicorn.Server, "run", boom)


@pytest.fixture
def no_browser(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    opened: list[str] = []
    monkeypatch.setattr(cli.threading, "Timer", lambda *a, **k: _NullTimer(opened, a))
    return opened


class _NullTimer:
    def __init__(self, sink: list[str], args) -> None:
        self.sink = sink
        self.args = args

    def start(self) -> None:
        self.sink.append("scheduled")


def base_argv(tmp_path: Path) -> list[str]:
    return ["--download-dir", str(tmp_path / "dl"), "--port", "8899"]


@pytest.fixture(autouse=True)
def isolated_config(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("SAVEME_DOWNLOAD_ROOT", str(tmp_path))
    monkeypatch.setenv("SAVEME_RUNTIME_CONFIG_PATH", str(tmp_path / "runtime.json"))


# -- --reload --------------------------------------------------------------


def test_reload_uses_the_import_string_from_source(
    tmp_path: Path, fake_uvicorn, no_browser
) -> None:
    assert cli.main([*base_argv(tmp_path), "--reload", "--no-open"]) == 0
    app, kwargs = fake_uvicorn[0]
    assert app == "saveme.app:app"
    assert kwargs["reload"] is True


def test_reload_is_ignored_when_frozen(
    frozen, tmp_path: Path, fake_uvicorn, no_browser, capsys: pytest.CaptureFixture[str]
) -> None:
    """The reloader re-executes sys.argv in a child process; frozen, argv[0] is
    the bootloader and 'saveme.app:app' is not importable from it."""
    assert cli.main([*base_argv(tmp_path), "--reload", "--no-open"]) == 0
    app, kwargs = fake_uvicorn[0]
    assert app != "saveme.app:app"
    assert "reload" not in kwargs
    assert "--reload is a development flag" in capsys.readouterr().err


# -- --open ----------------------------------------------------------------


def test_browser_stays_closed_from_source(tmp_path: Path, fake_uvicorn, no_browser) -> None:
    cli.main(base_argv(tmp_path))
    assert no_browser == []


def test_browser_opens_by_default_when_frozen(
    frozen, tmp_path: Path, fake_uvicorn, no_browser
) -> None:
    """A double-clicked app that binds a port and shows nothing looks broken."""
    cli.main(base_argv(tmp_path))
    assert no_browser == ["scheduled"]


def test_no_open_overrides_the_frozen_default(
    frozen, tmp_path: Path, fake_uvicorn, no_browser
) -> None:
    cli.main([*base_argv(tmp_path), "--no-open"])
    assert no_browser == []


def test_open_forces_it_from_source(tmp_path: Path, fake_uvicorn, no_browser) -> None:
    cli.main([*base_argv(tmp_path), "--open"])
    assert no_browser == ["scheduled"]


# -- failure surfacing -----------------------------------------------------


def test_port_in_use_is_reported_with_the_port(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, no_browser, capsys
) -> None:
    break_server_run(monkeypatch, OSError(errno.EADDRINUSE, "Address already in use"))
    assert cli.main([*base_argv(tmp_path), "--no-open"]) == 1
    err = capsys.readouterr().err
    assert "8899" in err
    assert "already has that port" in err


def test_startup_error_is_reported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, no_browser, capsys
) -> None:
    """Raised during lifespan, e.g. the download directory is not writable."""
    from saveme.errors import ConfigError

    break_server_run(monkeypatch, ConfigError("Cannot write to /nope", code="not_writable"))
    assert cli.main([*base_argv(tmp_path), "--no-open"]) == 1
    assert "Cannot write to /nope" in capsys.readouterr().err


def test_unusable_download_dir_fails_before_uvicorn(
    tmp_path: Path, fake_uvicorn, no_browser, capsys
) -> None:
    """Checked up front, because uvicorn catches a failed lifespan, logs a
    traceback and raises SystemExit(3) — which in a windowed build means the
    window closes with no explanation at all."""
    assert cli.main(["--download-dir", "relative/path", "--no-open"]) == 1
    assert "outside the allowed root" in capsys.readouterr().err
    assert fake_uvicorn == [], "uvicorn must not be started with a bad download dir"


def test_uvicorn_systemexit_is_surfaced(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, no_browser, capsys
) -> None:
    break_server_run(monkeypatch, SystemExit(3))
    assert cli.main([*base_argv(tmp_path), "--no-open"]) == 1
    assert "could not start (exit 3)" in capsys.readouterr().err


def test_clean_uvicorn_exit_is_success(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, no_browser
) -> None:
    break_server_run(monkeypatch, SystemExit(0))
    assert cli.main([*base_argv(tmp_path), "--no-open"]) == 0


def test_alert_is_a_noop_from_source(monkeypatch: pytest.MonkeyPatch) -> None:
    """Never pop a dialog during `uv run saveme` or a test run."""
    called: list[str] = []
    monkeypatch.setattr(cli.subprocess, "run", lambda *a, **k: called.append("ran"))
    cli._alert("boom")
    assert called == []


# -- stdio -----------------------------------------------------------------


def test_main_survives_a_none_stdout(
    tmp_path: Path, fake_uvicorn, no_browser, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A windowed build starts with stdout and stderr set to None."""
    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(sys, "stderr", None)
    assert cli.main([*base_argv(tmp_path), "--no-open"]) == 0
    assert sys.stdout is not None
    assert sys.stderr is not None


def test_version_flag_works_with_none_stdout(monkeypatch: pytest.MonkeyPatch) -> None:
    """argparse writes --version to stdout and then calls parser.exit()."""
    monkeypatch.setattr(sys, "stdout", None)
    with pytest.raises(SystemExit) as exc:
        cli.main(["--version"])
    assert exc.value.code == 0
