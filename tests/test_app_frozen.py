from __future__ import annotations

import mimetypes
import shutil
import sys

import pytest
from httpx import ASGITransport, AsyncClient

from saveme.app import create_app
from saveme.config import ConfigState


async def test_static_is_served_from_the_payload_when_frozen(
    frozen, config_state: ConfigState, ffmpeg_present, monkeypatch: pytest.MonkeyPatch
) -> None:
    """importlib.resources has no real directory inside a frozen build, and
    Starlette's StaticFiles stats the path for real."""
    import saveme.app as app_module

    monkeypatch.setattr(app_module, "detect_ffmpeg", lambda _settings: ffmpeg_present)
    app = create_app(config_state)
    transport = ASGITransport(app=app)
    async with (
        AsyncClient(transport=transport, base_url="http://127.0.0.1:8765") as client,
        app.router.lifespan_context(app),
    ):
        response = await client.get("/")
        assert response.status_code == 200
        assert "<title>saveme</title>" in response.text
        assert (await client.get("/app.js")).status_code == 200


def test_missing_static_names_the_real_cause(frozen, config_state: ConfigState) -> None:
    shutil.rmtree(frozen.static)
    with pytest.raises(RuntimeError, match="extracted incompletely"):
        create_app(config_state)


def test_js_mime_type_is_pinned(config_state: ConfigState) -> None:
    """Browsers refuse a type="module" script served as text/plain, which is
    what a stale Windows registry mapping produces."""
    create_app(config_state)
    guessed = mimetypes.guess_type("app.js")[0]
    assert guessed is not None
    assert "javascript" in guessed
    assert "css" in (mimetypes.guess_type("style.css")[0] or "")


def test_module_level_app_is_lazy_and_cached() -> None:
    import saveme.app as app_module

    assert app_module._app is None, "importing the module must not build the app"
    first = app_module.app
    assert app_module._app is not None
    assert app_module.app is first


def test_unknown_module_attribute_still_raises() -> None:
    import saveme.app as app_module

    with pytest.raises(AttributeError, match="no attribute 'nope'"):
        _ = app_module.nope


def test_logging_survives_a_none_stderr(
    config_state: ConfigState, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A windowed build starts with stderr set to None; StreamHandler would
    fail on its first record."""
    import logging

    monkeypatch.setattr(sys, "stderr", None)
    create_app(config_state)
    logging.getLogger("saveme.test").warning("must not raise")


def test_frozen_build_logs_to_a_file(
    frozen, config_state: ConfigState, monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    """Someone whose double-clicked app closed instantly has nowhere else to look."""
    import logging

    from saveme import resources

    target = tmp_path / "logs" / "saveme.log"
    monkeypatch.setattr(resources, "log_file", lambda: target)
    monkeypatch.setattr("saveme.app.log_file", lambda: target)

    create_app(config_state)
    logging.getLogger("saveme.test").warning("hello from the packaged build")
    for handler in logging.getLogger().handlers:
        handler.flush()

    assert target.is_file()
    assert "hello from the packaged build" in target.read_text(encoding="utf-8")
