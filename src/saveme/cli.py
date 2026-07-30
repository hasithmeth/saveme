"""Command-line entry point."""

from __future__ import annotations

import argparse
import sys
import threading
import webbrowser

from . import __version__


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="saveme",
        description="Local-first video downloader built on yt-dlp.",
    )
    parser.add_argument("--host", help="Bind address (default 127.0.0.1).")
    parser.add_argument("--port", type=int, help="Port to listen on (default 8765).")
    parser.add_argument("--download-dir", help="Where downloads are saved.")
    parser.add_argument("--reload", action="store_true", help="Auto-reload on code changes.")
    parser.add_argument("--open", action="store_true", help="Open a browser once started.")
    parser.add_argument("--version", action="version", version=f"saveme {__version__}")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    import uvicorn

    from .app import create_app
    from .config import build_config

    overrides: dict[str, object] = {}
    if args.host:
        overrides["host"] = args.host
    if args.port:
        overrides["port"] = args.port
    if args.download_dir:
        overrides["download_dir"] = args.download_dir

    state = build_config(**overrides)
    settings = state.settings
    url = f"http://{'localhost' if settings.is_loopback else settings.host}:{settings.port}"

    if args.open:
        threading.Timer(1.5, lambda: webbrowser.open(url)).start()

    print(f"saveme {__version__} -> {url}", file=sys.stderr)
    print(f"downloads -> {settings.download_dir}", file=sys.stderr)

    if args.reload:
        # --reload requires the import-string form; it re-imports the module in
        # a subprocess, so CLI overrides must travel through the environment.
        import os

        for key, value in overrides.items():
            os.environ[f"SAVEME_{key.upper()}"] = str(value)
        uvicorn.run(
            "saveme.app:app",
            host=settings.host,
            port=settings.port,
            reload=True,
            log_level=settings.log_level.lower(),
        )
    else:
        uvicorn.run(
            create_app(state),
            host=settings.host,
            port=settings.port,
            log_level=settings.log_level.lower(),
        )
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
