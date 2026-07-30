from __future__ import annotations

import json
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient

from saveme.config import ConfigState, Settings
from saveme.system import FFmpegInfo

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture(autouse=True)
def _restore_logging() -> Iterator[None]:
    """Undo `_configure_logging`'s `force=True` between tests.

    It installs a StreamHandler bound to whatever `sys.stderr` was at call
    time. pytest swaps that object per test, so without this a handler from an
    earlier test writes to a closed stream and prints "--- Logging error ---".
    """
    import logging

    root = logging.getLogger()
    saved = root.handlers[:]
    level = root.level
    try:
        yield
    finally:
        for handler in root.handlers[:]:
            if handler not in saved:
                root.removeHandler(handler)
                handler.close()
        root.handlers[:] = saved
        root.setLevel(level)


@dataclass
class FrozenLayout:
    """Paths inside the fake PyInstaller onedir tree built by the `frozen` fixture."""

    app_dir: Path  # holds the launcher; sys.executable lives here
    internal: Path  # sys._MEIPASS
    static: Path
    bundle_ffmpeg: Path  # ffmpeg dir inside the payload
    app_ffmpeg: Path  # ffmpeg dir beside the launcher (not created by default)


@pytest.fixture
def frozen(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> FrozenLayout:
    """Make the process look like a PyInstaller onedir build.

    The layout mirrors the real one exactly — launcher beside `_internal`, which
    is `sys._MEIPASS` — so tests exercise the same branches the shipped binary
    takes. monkeypatch restores all three attributes afterwards, including
    deleting the ones it created.
    """
    app_dir = tmp_path / "dist" / "saveme"
    internal = app_dir / "_internal"
    static = internal / "saveme" / "static"
    static.mkdir(parents=True)
    (static / "index.html").write_text("<title>saveme</title>", encoding="utf-8")
    (static / "app.js").write_text("// frozen", encoding="utf-8")
    (static / "style.css").write_text("/* frozen */", encoding="utf-8")

    bundle_ffmpeg = internal / "ffmpeg"
    bundle_ffmpeg.mkdir(parents=True)

    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(internal), raising=False)
    monkeypatch.setattr(sys, "executable", str(app_dir / "saveme"))

    return FrozenLayout(
        app_dir=app_dir,
        internal=internal,
        static=static,
        bundle_ffmpeg=bundle_ffmpeg,
        app_ffmpeg=app_dir / "ffmpeg",
    )


def load_fixture(name: str) -> Any:
    return json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))


@pytest.fixture
def single_video_info() -> dict:
    return load_fixture("single_video")


@pytest.fixture
def playlist_flat_info() -> dict:
    return load_fixture("playlist_flat")


@pytest.fixture
def channel_nested_info() -> dict:
    return load_fixture("channel_nested")


@pytest.fixture
def progress_events() -> dict:
    return load_fixture("progress_events")


@pytest.fixture
def ffmpeg_present() -> FFmpegInfo:
    return FFmpegInfo(
        available=True,
        path="/usr/bin/ffmpeg",
        version="6.1.1",
        source="path",
        has_ffprobe=True,
        install_hint="sudo apt install -y ffmpeg",
    )


@pytest.fixture
def ffmpeg_missing() -> FFmpegInfo:
    return FFmpegInfo(available=False, source="missing", install_hint="sudo apt install -y ffmpeg")


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(
        download_dir=tmp_path / "downloads",
        download_root=tmp_path,
        runtime_config_path=tmp_path / "runtime.json",
        max_concurrent_downloads=2,
        job_retention_hours=24.0,
        port=8765,
    )


@pytest.fixture
def config_state(settings: Settings) -> ConfigState:
    return ConfigState(settings, {"download_dir": "env", "default_preset": "default"})


class FakeYDL:
    """Stands in for YoutubeDL.

    `download` replays scripted progress-hook dicts on the calling (worker)
    thread, so job tests exercise the real cross-thread update path rather than
    a mocked-out one.
    """

    def __init__(self, opts: dict[str, Any]) -> None:
        self.opts = opts
        self.info: dict[str, Any] = {}
        self.events: list[dict[str, Any]] = []
        self.pp_events: list[dict[str, Any]] = []
        self.raises: Exception | None = None

    def __enter__(self) -> FakeYDL:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    @staticmethod
    def sanitize_info(info: dict[str, Any]) -> dict[str, Any]:
        return info

    def extract_info(self, url: str, download: bool = False) -> dict[str, Any]:
        for event in self.events:
            for hook in self.opts.get("progress_hooks", []):
                hook(dict(event))
        for event in self.pp_events:
            for hook in self.opts.get("postprocessor_hooks", []):
                hook(dict(event))
        if self.raises is not None:
            raise self.raises
        return self.info


@pytest.fixture
async def client(config_state: ConfigState, ffmpeg_present: FFmpegInfo) -> Iterator[AsyncClient]:
    from saveme.app import create_app

    app = create_app(config_state)
    transport = ASGITransport(app=app)
    async with (
        AsyncClient(transport=transport, base_url="http://127.0.0.1:8765") as c,
        _lifespan(app, ffmpeg_present),
    ):
        yield c


@pytest.fixture
async def client_no_ffmpeg(
    config_state: ConfigState, ffmpeg_missing: FFmpegInfo
) -> Iterator[AsyncClient]:
    from saveme.app import create_app

    app = create_app(config_state)
    transport = ASGITransport(app=app)
    async with (
        AsyncClient(transport=transport, base_url="http://127.0.0.1:8765") as c,
        _lifespan(app, ffmpeg_missing),
    ):
        yield c


@pytest.fixture
async def client_factory(ffmpeg_present: FFmpegInfo):
    """Build a client from a customized ConfigState.

    `tests/` is not an importable package, so tests cannot reach into this
    module directly — they take this fixture instead.
    """
    from contextlib import AsyncExitStack

    from saveme.app import create_app

    async with AsyncExitStack() as stack:

        async def make(state: ConfigState, ffmpeg: FFmpegInfo | None = None) -> AsyncClient:
            app = create_app(state)
            c = await stack.enter_async_context(
                AsyncClient(
                    transport=ASGITransport(app=app), base_url="http://127.0.0.1:8765"
                )
            )
            await stack.enter_async_context(_lifespan(app, ffmpeg or ffmpeg_present))
            return c

        yield make


class _lifespan:
    """Run the app's lifespan but pin ffmpeg detection to a fixture."""

    def __init__(self, app, ffmpeg: FFmpegInfo) -> None:
        self.app = app
        self.ffmpeg = ffmpeg
        self._cm = None

    async def __aenter__(self):
        import saveme.app as app_module

        self._orig = app_module.detect_ffmpeg
        app_module.detect_ffmpeg = lambda _settings: self.ffmpeg
        self._cm = self.app.router.lifespan_context(self.app)
        await self._cm.__aenter__()
        return self.app

    async def __aexit__(self, *exc):
        import saveme.app as app_module

        try:
            await self._cm.__aexit__(*exc)
        finally:
            app_module.detect_ffmpeg = self._orig
