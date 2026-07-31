"""Command-line entry point."""

from __future__ import annotations

import argparse
import json
import logging
import os
import subprocess
import sys
import threading
import webbrowser

from . import __version__
from .resources import ensure_stdio, is_frozen, log_file, subprocess_kwargs

log = logging.getLogger(__name__)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="saveme",
        description="Local-first video downloader built on yt-dlp.",
    )
    parser.add_argument("--host", help="Bind address (default 127.0.0.1).")
    parser.add_argument("--port", type=int, help="Port to listen on (default 8765).")
    parser.add_argument("--download-dir", help="Where downloads are saved.")
    parser.add_argument("--reload", action="store_true", help="Auto-reload on code changes.")
    parser.add_argument(
        "--open",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Open a browser once started (default: on for the packaged build).",
    )
    parser.add_argument("--version", action="version", version=f"saveme {__version__}")
    return parser


def _alert(message: str) -> None:
    """Show a native error dialog. Only useful for a build with no console.

    Deliberately not tkinter: it would add ~10 MB to every archive and pull a
    whole Tcl/Tk runtime into the bundle for one error box.
    """
    if not is_frozen():
        return
    try:
        if sys.platform == "win32":
            import ctypes

            ctypes.windll.user32.MessageBoxW(None, message, "saveme", 0x10)  # type: ignore[attr-defined]
        elif sys.platform == "darwin":
            # json.dumps gives a double-quoted, backslash-escaped literal,
            # which is also valid AppleScript string syntax.
            script = f'display alert "saveme" message {json.dumps(message)} as critical'
            subprocess.run(  # noqa: S603
                ["/usr/bin/osascript", "-e", script],
                check=False,
                timeout=60,
                **subprocess_kwargs(),
            )
    except Exception:  # noqa: BLE001 - failing to report an error is not worth raising
        log.debug("could not show an error dialog", exc_info=True)


def _fatal(message: str) -> int:
    log.error("%s", message)
    print(f"saveme: {message}", file=sys.stderr)
    _alert(message)
    return 1


def _open_browser(url: str) -> None:
    try:
        if not webbrowser.open(url):
            log.warning("could not open a browser; go to %s manually", url)
    except Exception:  # noqa: BLE001 - a minimal Linux install has no xdg-open
        log.warning("could not open a browser; go to %s manually", url)


def main(argv: list[str] | None = None) -> int:
    # First, before argparse: a windowed build starts with stdout and stderr
    # set to None, and --help/--version would die inside parser.exit().
    ensure_stdio()
    if sys.platform == "win32":
        import multiprocessing

        multiprocessing.freeze_support()

    args = build_parser().parse_args(argv)

    import uvicorn

    from .app import create_app
    from .config import build_config, validate_download_dir
    from .errors import SaveMeError

    # --reload uses uvicorn's import-string form, and its reloader re-executes
    # sys.argv in a child process. Frozen, sys.argv[0] is the bootloader and
    # "saveme.app:app" is not importable from it. Warn and carry on rather than
    # refuse to start.
    if args.reload and is_frozen():
        print("saveme: --reload is a development flag; ignoring.", file=sys.stderr)
        args.reload = False

    overrides: dict[str, object] = {}
    if args.host:
        overrides["host"] = args.host
    if args.port:
        overrides["port"] = args.port
    if args.download_dir:
        overrides["download_dir"] = args.download_dir

    try:
        state = build_config(**overrides)
    except Exception as exc:  # noqa: BLE001 - surfaced, not swallowed
        return _fatal(f"Configuration failed: {exc}")

    settings = state.settings

    # Validate the download directory here as well as in the lifespan. uvicorn
    # catches lifespan exceptions, logs a traceback and raises SystemExit(3) —
    # so without this the user gets a stack trace they cannot act on, or in a
    # windowed build a window that closes with no explanation at all.
    try:
        validate_download_dir(settings.download_dir, root=settings.download_root)
    except SaveMeError as exc:
        return _fatal(exc.message)
    url = f"http://{'localhost' if settings.is_loopback else settings.host}:{settings.port}"

    # A double-clicked app that binds a port and shows nothing looks broken.
    if args.open if args.open is not None else is_frozen():
        threading.Timer(1.5, lambda: _open_browser(url)).start()

    print(f"saveme {__version__} -> {url}", file=sys.stderr)
    print(f"downloads -> {settings.download_dir}", file=sys.stderr)
    if (path := log_file()) is not None:
        print(f"log -> {path}", file=sys.stderr)

    try:
        if args.reload:
            # The reloader re-imports in a subprocess, so CLI overrides have to
            # travel through the environment.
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
            # Server rather than uvicorn.run(): the Quit button and the idle
            # watchdog both need a handle to stop this, and `should_exit` is
            # the only way that works the same on Windows -- os.kill(SIGINT)
            # does not, and there is no console there to deliver a Ctrl-C to.
            application = create_app(state)
            server = uvicorn.Server(
                uvicorn.Config(
                    application,
                    host=settings.host,
                    port=settings.port,
                    log_level=settings.log_level.lower(),
                )
            )

            def request_shutdown() -> None:
                server.should_exit = True

            application.state.request_shutdown = request_shutdown
            server.run()
    except OSError as exc:
        return _fatal(
            f"Could not listen on {settings.host}:{settings.port} — "
            f"{exc.strerror or exc}. Another program (or a second copy of saveme) "
            f"already has that port. Try another, e.g. --port {settings.port + 1}."
        )
    except SaveMeError as exc:
        # e.g. the download directory is not writable, raised during lifespan.
        return _fatal(exc.message)
    except SystemExit as exc:
        # uvicorn converts a failed lifespan into SystemExit(3) after logging
        # the traceback itself. Backstop for anything the pre-checks missed.
        code = exc.code if isinstance(exc.code, int) else 1
        if code:
            where = f" See {path} for details." if (path := log_file()) else ""
            return _fatal(f"saveme could not start (exit {code}).{where}")
        return 0
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
