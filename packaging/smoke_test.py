#!/usr/bin/env python3
"""Launch a built artifact and prove it actually works.

Everything a unit test cannot reach lives here: the frozen static mount, the
bundled ffmpeg executing from inside the bundle, the MIME type of app.js, and a
clean shutdown through the job manager's bounded join.

Deliberately hermetic — the media it downloads is generated on the spot by the
bundle's own ffmpeg and served from a local http.server, so this never touches a
real video site and cannot be broken by an extractor change.

    python packaging/smoke_test.py --binary dist/saveme/saveme

Stdlib only, so it runs on a bare runner.
"""

from __future__ import annotations

import argparse
import contextlib
import functools
import http.server
import json
import os
import signal
import socket
import socketserver
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

JOB_TIMEOUT = 240
BOOT_TIMEOUT = 120
SHUTDOWN_TIMEOUT = 45

_failures: list[str] = []


def check(ok: bool, message: str) -> None:
    print(f"  {'ok  ' if ok else 'FAIL'}  {message}", flush=True)
    if not ok:
        _failures.append(message)


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _headers(message) -> dict[str, str]:
    """Lower-case the keys: HTTP header names are case-insensitive and uvicorn
    sends them lower-case, so a plain dict lookup for "Content-Type" misses."""
    return {key.lower(): value for key, value in message.items()}


def get(url: str) -> tuple[int, bytes, dict[str, str]]:
    try:
        with urllib.request.urlopen(url, timeout=30) as response:
            return response.status, response.read(), _headers(response.headers)
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read(), _headers(exc.headers)


def post(url: str, payload: dict) -> tuple[int, dict]:
    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=120) as response:
            return response.status, json.loads(response.read())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read() or b"{}")


def find_bundled_ffmpeg(binary: Path) -> Path | None:
    """Locate ffmpeg the way the app itself does — inside the bundle."""
    name = "ffmpeg.exe" if os.name == "nt" else "ffmpeg"
    # .app bundles nest deeper, so search from a couple of levels up.
    for root in (binary.parent, binary.parent.parent, binary.parent.parent.parent):
        for found in root.rglob(name):
            if found.is_file():
                return found
    return None


def make_clip(ffmpeg: Path, out: Path) -> None:
    """A two-second clip, produced by the bundle's own ffmpeg.

    mpeg4 + aac rather than libx264: native encoders only, so this keeps
    working regardless of which ffmpeg variant is bundled.
    """
    subprocess.run(  # noqa: S603
        [
            str(ffmpeg), "-y", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", "testsrc=size=160x120:rate=10:duration=2",
            "-f", "lavfi", "-i", "sine=frequency=440:duration=2",
            "-c:v", "mpeg4", "-c:a", "aac", "-shortest", str(out),
        ],
        check=True,
        timeout=180,
    )


@contextlib.contextmanager
def serve(directory: Path):
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(directory))

    class Quiet(socketserver.TCPServer):
        allow_reuse_address = True

    with Quiet(("127.0.0.1", 0), handler) as httpd:
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        try:
            yield f"http://127.0.0.1:{httpd.server_address[1]}"
        finally:
            httpd.shutdown()


def wait_for_health(base: str, proc: subprocess.Popen) -> dict | None:
    deadline = time.time() + BOOT_TIMEOUT
    while time.time() < deadline:
        if proc.poll() is not None:
            output = proc.stdout.read() if proc.stdout else ""
            print(f"\nprocess exited early with {proc.returncode}:\n{output}", flush=True)
            return None
        try:
            status, body, _ = get(f"{base}/api/health")
            if status == 200:
                return json.loads(body)
        except OSError:
            pass
        time.sleep(1)
    return None


def stop(proc: subprocess.Popen) -> None:
    if proc.poll() is not None:
        return
    if os.name == "nt":
        # A console=False build may not receive CTRL_BREAK_EVENT at all, so go
        # straight to terminate on Windows.
        proc.terminate()
    else:
        proc.send_signal(signal.SIGINT)
    try:
        proc.wait(timeout=SHUTDOWN_TIMEOUT)
    except subprocess.TimeoutExpired:
        proc.kill()
        check(False, f"shut down within {SHUTDOWN_TIMEOUT}s")
    else:
        check(True, "shut down cleanly")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", required=True)
    parser.add_argument("--expect-ffmpeg-source", default="frozen")
    args = parser.parse_args(argv)

    binary = Path(args.binary).resolve()
    print(f"smoke testing {binary}", flush=True)

    check(binary.is_file(), "the built binary exists")
    if not binary.is_file():
        return 1
    if os.name != "nt":
        check(os.access(binary, os.X_OK), "the built binary is executable")

    bundled = find_bundled_ffmpeg(binary)
    check(bundled is not None, "ffmpeg is present inside the bundle")
    if bundled is None:
        return 1

    port = free_port()
    base = f"http://127.0.0.1:{port}"

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        downloads = root / "downloads"
        media = root / "media"
        media.mkdir()
        make_clip(bundled, media / "clip.mp4")
        check((media / "clip.mp4").stat().st_size > 0, "bundled ffmpeg produced a test clip")

        env = {
            **os.environ,
            # The download-directory jail defaults to ~, and the runner's temp
            # dir is not under it (on Windows it may be another drive entirely).
            "SAVEME_DOWNLOAD_ROOT": str(root),
            "SAVEME_RUNTIME_CONFIG_PATH": str(root / "runtime.json"),
            "SAVEME_LOG_LEVEL": "INFO",
            # This is a frozen binary, where exiting once the UI disconnects is
            # the default -- and this driver is headless, so it never opens the
            # liveness socket at all. Without this the server would quit part
            # way through the run on any machine slow enough to spend longer
            # than the grace period between steps.
            "SAVEME_EXIT_WHEN_IDLE": "false",
        }
        proc = subprocess.Popen(  # noqa: S603
            [
                str(binary),
                "--host", "127.0.0.1",
                "--port", str(port),
                "--download-dir", str(downloads),
                "--no-open",
            ],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )

        try:
            health = wait_for_health(base, proc)
            check(health is not None, "the server answered /api/health")
            if health is None:
                return 1

            ffmpeg = health["ffmpeg"]
            check(ffmpeg["available"] is True, "ffmpeg.available is true")
            check(
                ffmpeg["source"] == args.expect_ffmpeg_source,
                f"ffmpeg.source is {args.expect_ffmpeg_source!r} (got {ffmpeg['source']!r})",
            )
            check(ffmpeg["has_ffprobe"] is True, "ffprobe was found beside ffmpeg")
            check(bool(ffmpeg["version"]), f"ffmpeg reports a version: {ffmpeg['version']}")
            check(
                health["ytdlp_version"] not in {"unknown", ""},
                f"yt-dlp reports a version: {health['ytdlp_version']}",
            )
            check(health["download_dir_writable"] is True, "the download directory is writable")
            check(health["status"] == "ok", f"health status is ok (got {health['status']!r})")

            status, body, _ = get(f"{base}/")
            check(status == 200 and b"<title>" in body, "the UI is served from the bundle")
            status, body, headers = get(f"{base}/app.js")
            ctype = headers.get("content-type", "")
            check(status == 200, "app.js is served")
            # A module script served as text/plain is refused by every browser,
            # which is what a stale Windows registry MIME mapping produces.
            check(
                "javascript" in ctype or "ecmascript" in ctype,
                f"app.js has a JavaScript Content-Type (got {ctype!r})",
            )
            check(get(f"{base}/style.css")[0] == 200, "style.css is served")

            with serve(media) as media_base:
                url = f"{media_base}/clip.mp4"
                status, _ = post(f"{base}/api/extract", {"url": url})
                check(status == 200, "extraction of a local file succeeded")

                status, payload = post(
                    f"{base}/api/download",
                    {"items": [{"url": url}], "preset": "audio-m4a"},
                )
                check(status == 202, f"download enqueued (got {status})")
                if status != 202:
                    return 1

                job_id = payload["jobs"][0]["id"]
                deadline = time.time() + JOB_TIMEOUT
                job: dict = {}
                while time.time() < deadline:
                    _, raw, _ = get(f"{base}/api/jobs/{job_id}")
                    job = json.loads(raw)
                    if job["status"] in {"completed", "failed", "cancelled"}:
                        break
                    time.sleep(1)

                # audio-m4a runs FFmpegExtractAudio, so this is what proves the
                # bundled ffmpeg genuinely *executes* from inside the frozen
                # layout rather than merely answering -version.
                check(
                    job.get("status") == "completed",
                    f"the audio-m4a job completed (error={job.get('error')!r})",
                )
                written = [p for p in downloads.rglob("*") if p.is_file()]
                check(
                    bool(written) and written[0].stat().st_size > 0,
                    f"a non-empty file was written: {written[0].name if written else '-'}",
                )
        finally:
            stop(proc)

    if _failures:
        print(f"\nSMOKE FAIL — {len(_failures)} check(s) failed:", flush=True)
        for failure in _failures:
            print(f"  - {failure}", flush=True)
        return 1
    print("\nSMOKE PASS", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
