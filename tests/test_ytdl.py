from __future__ import annotations

from pathlib import Path

import pytest
from yt_dlp.networking.impersonate import ImpersonateTarget

from saveme.config import Settings
from saveme.system import FFmpegInfo
from saveme.ytdl import base_opts, impersonate_target


@pytest.fixture(autouse=True)
def _clear_probe_cache():
    """`_target_available` is lru_cached, so a real probe in one test would
    otherwise decide the answer for every test after it."""
    from saveme.ytdl import _target_available

    _target_available.cache_clear()
    yield
    _target_available.cache_clear()


@pytest.fixture
def available(monkeypatch: pytest.MonkeyPatch):
    """Pretend a backend is installed, so the tests do not depend on whether
    curl_cffi happens to be present in the environment running them."""
    monkeypatch.setattr("saveme.ytdl._target_available", lambda _target: True)


@pytest.fixture
def unavailable(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr("saveme.ytdl._target_available", lambda _target: False)


def _settings(tmp_path: Path, **overrides) -> Settings:
    return Settings(
        download_dir=tmp_path / "downloads",
        download_root=tmp_path,
        runtime_config_path=tmp_path / "runtime.json",
        **overrides,
    )


# -- target resolution -----------------------------------------------------


def test_auto_resolves_to_a_wildcard_target(tmp_path: Path, available) -> None:
    target = impersonate_target(_settings(tmp_path, impersonate="auto"))
    # No client/version/os pinned: matches whatever the backend supports.
    assert target == ImpersonateTarget()


def test_auto_is_the_default(tmp_path: Path, available) -> None:
    assert impersonate_target(_settings(tmp_path)) == ImpersonateTarget()


@pytest.mark.parametrize("value", ["off", "OFF", "false", "no", "none", "0", "", "   "])
def test_disabling_values_resolve_to_none(tmp_path: Path, value: str, available) -> None:
    assert impersonate_target(_settings(tmp_path, impersonate=value)) is None


def test_explicit_target_is_parsed(tmp_path: Path, available) -> None:
    target = impersonate_target(_settings(tmp_path, impersonate="chrome:windows-10"))
    assert target == ImpersonateTarget("chrome", os="windows", os_version="10")


def test_invalid_target_degrades_instead_of_raising(tmp_path: Path, available) -> None:
    """A typo in the env var must not take the whole app down."""
    assert impersonate_target(_settings(tmp_path, impersonate="chrome::bogus:x")) is None


def test_unavailable_backend_resolves_to_none(tmp_path: Path, unavailable) -> None:
    """The critical case: YoutubeDL raises from its constructor when handed an
    unavailable target, so returning one here would fail every download on
    every site, not just the sites that need impersonation."""
    assert impersonate_target(_settings(tmp_path, impersonate="auto")) is None


def test_unavailable_backend_warns(
    tmp_path: Path, unavailable, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level("WARNING", logger="saveme.ytdl"):
        impersonate_target(_settings(tmp_path, impersonate="auto"))
    assert "curl-cffi" in caplog.text


# -- wiring into the options dict ------------------------------------------


def test_base_opts_sets_impersonate(tmp_path: Path, available) -> None:
    opts = base_opts(_settings(tmp_path, impersonate="auto"))
    assert opts["impersonate"] == ImpersonateTarget()


def test_base_opts_omits_impersonate_when_off(tmp_path: Path, available) -> None:
    """Absent, not None. yt-dlp only validates the key when it is truthy, but
    an explicit None would still be handed to every request handler."""
    assert "impersonate" not in base_opts(_settings(tmp_path, impersonate="off"))


def test_base_opts_omits_impersonate_when_unavailable(tmp_path: Path, unavailable) -> None:
    assert "impersonate" not in base_opts(_settings(tmp_path, impersonate="auto"))


def test_impersonation_does_not_disturb_other_opts(tmp_path: Path, available) -> None:
    ffmpeg = FFmpegInfo(
        available=True, path="/usr/bin/ffmpeg", version="6.1", source="path", install_hint=""
    )
    opts = base_opts(_settings(tmp_path, cookies_from_browser="firefox"), ffmpeg)
    assert opts["impersonate"] == ImpersonateTarget()
    assert opts["cookiesfrombrowser"] == ("firefox", None, None, None)
    assert opts["ffmpeg_location"] == "/usr/bin/ffmpeg"
    assert opts["ignoreerrors"] is False


# -- the probe itself ------------------------------------------------------


def test_probe_reports_a_bool_against_real_yt_dlp() -> None:
    """Runs the unpatched probe against the installed yt-dlp. Asserts the
    contract (never raises, always a bool) rather than the answer, which
    depends on whether curl_cffi is installed here."""
    from saveme.ytdl import _target_available

    assert isinstance(_target_available(ImpersonateTarget()), bool)


def test_probe_survives_a_broken_yt_dlp(monkeypatch: pytest.MonkeyPatch) -> None:
    import saveme.ytdl as ytdl

    ytdl._target_available.cache_clear()

    class Boom:
        def __init__(self, *a, **kw):
            raise RuntimeError("no networking stack")

    monkeypatch.setattr("yt_dlp.YoutubeDL", Boom)
    assert ytdl._target_available(ImpersonateTarget()) is False
