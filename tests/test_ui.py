"""Browser tests for the web UI. Deselected by default; run with `pytest -m ui`.

    uv sync --group ui && uv run playwright install chromium
    uv run pytest -m ui

The rest of the suite tests the API; nothing else tests the 800 lines of
`static/app.js`, and most of what changed there is only observable in a real
layout engine — an ellipsis that does not engage, a media query that loses to
source order, a poll tick that overwrites a field the user is typing into.

These drive a real server against a local media server, so they stay offline.
The media is random bytes with a video extension: yt-dlp's generic extractor
keys off the Content-Type header and never decodes the body, and no test here
looks at pixels.
"""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import threading
import time
import uuid
from collections.abc import Iterator
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

pytestmark = pytest.mark.ui

pytest.importorskip("playwright", reason="pip install playwright && playwright install chromium")

from playwright.sync_api import Page, sync_playwright  # noqa: E402

# Long enough that a rename typed mid-download outlasts several 750ms poll
# ticks, short enough that the suite stays bearable.
THROTTLE_CHUNK = 64 * 1024
THROTTLE_DELAY = 0.15
SLOW_BYTES = 2 * 1024 * 1024

IPHONE = {
    "viewport": {"width": 390, "height": 844},
    "device_scale_factor": 3,
    "is_mobile": True,
    "has_touch": True,
    "user_agent": (
        "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 "
        "(KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1"
    ),
}


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class _MediaHandler(SimpleHTTPRequestHandler):
    """Serves the fixture directory, dribbling out `slow.mp4`."""

    def copyfile(self, source, outputfile):  # noqa: ANN001
        if not self.path.endswith("slow.mp4"):
            return super().copyfile(source, outputfile)
        while chunk := source.read(THROTTLE_CHUNK):
            outputfile.write(chunk)
            time.sleep(THROTTLE_DELAY)
        return None

    def log_message(self, *args) -> None:  # noqa: ANN002
        pass


@pytest.fixture(scope="module")
def media(tmp_path_factory: pytest.TempPathFactory) -> Iterator[dict[str, str]]:
    root = tmp_path_factory.mktemp("media")
    (root / "sample.mp4").write_bytes(os.urandom(64 * 1024))
    (root / "big.mp4").write_bytes(os.urandom(256 * 1024))
    (root / "slow.mp4").write_bytes(os.urandom(SLOW_BYTES))

    # Threaded, or the throttled response would block every other request.
    server = ThreadingHTTPServer(
        ("127.0.0.1", 0), partial(_MediaHandler, directory=str(root))
    )
    base = f"http://127.0.0.1:{server.server_address[1]}"
    # Written after binding, because it has to name the port it got.
    (root / "gallery.html").write_text(
        "<!doctype html><title>Sample Gallery</title><h1>Sample Gallery</h1>"
        f'<video src="{base}/sample.mp4" controls></video>'
        f'<video src="{base}/big.mp4" controls></video>',
        encoding="utf-8",
    )
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        names = ("sample.mp4", "big.mp4", "slow.mp4", "gallery.html")
        yield {name: f"{base}/{name}" for name in names}
    finally:
        server.shutdown()


@pytest.fixture(scope="module")
def download_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return tmp_path_factory.mktemp("downloads")


@pytest.fixture(scope="module")
def base_url(tmp_path_factory: pytest.TempPathFactory, download_dir: Path) -> Iterator[str]:
    """A real `saveme` process — the UI talks to the API over HTTP, not ASGI."""
    import httpx

    port = _free_port()
    env = {
        **os.environ,
        "SAVEME_DOWNLOAD_DIR": str(download_dir),
        "SAVEME_DOWNLOAD_ROOT": str(download_dir.parent),
        "SAVEME_RUNTIME_CONFIG_PATH": str(tmp_path_factory.mktemp("cfg") / "runtime.json"),
        "SAVEME_MAX_CONCURRENT_DOWNLOADS": "2",
        "SAVEME_LOG_LEVEL": "WARNING",
    }
    proc = subprocess.Popen(
        [sys.executable, "-m", "saveme", "--port", str(port)],
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.STDOUT,
    )
    url = f"http://127.0.0.1:{port}"
    try:
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                raise RuntimeError(f"saveme exited with {proc.returncode}")
            try:
                if httpx.get(f"{url}/api/health", timeout=2).status_code == 200:
                    break
            except httpx.HTTPError:
                time.sleep(0.2)
        else:
            raise RuntimeError("saveme did not come up")
        yield url
    finally:
        proc.terminate()
        proc.wait(timeout=15)


@pytest.fixture(scope="module")
def browser():  # noqa: ANN201
    with sync_playwright() as pw:
        # An override for environments with a chromium outside the usual
        # PLAYWRIGHT_BROWSERS_PATH layout.
        path = os.environ.get("SAVEME_UI_CHROMIUM")
        browser = pw.chromium.launch(executable_path=path) if path else pw.chromium.launch()
        try:
            yield browser
        finally:
            browser.close()


def _new_page(browser, base_url: str, errors: list[str], **context_args) -> Page:  # noqa: ANN001
    context = browser.new_context(**context_args)
    page = context.new_page()
    page.on("pageerror", lambda exc: errors.append(f"pageerror: {exc}"))
    page.goto(base_url, wait_until="networkidle")
    # Jobs live in the server process for the whole module.
    page.evaluate("() => fetch('/api/jobs/clear-completed', {method: 'POST'})")
    page.wait_for_timeout(300)
    page.reload(wait_until="networkidle")
    return page


@pytest.fixture
def errors() -> Iterator[list[str]]:
    found: list[str] = []
    yield found
    assert not found, found


@pytest.fixture
def page(browser, base_url: str, errors: list[str]) -> Iterator[Page]:  # noqa: ANN001
    page = _new_page(browser, base_url, errors, viewport={"width": 1440, "height": 900})
    yield page
    page.context.close()


@pytest.fixture
def phone(browser, base_url: str, errors: list[str]) -> Iterator[Page]:  # noqa: ANN001
    page = _new_page(browser, base_url, errors, **IPHONE)
    yield page
    page.context.close()


def _extract(page: Page, *urls: str, expect: int) -> None:
    page.fill("#url-input", "\n".join(urls))
    page.click("#extract-button")
    page.wait_for_function(
        """(n) => document.querySelectorAll('.extraction').length === n
                 && [...document.querySelectorAll('.extraction-spinner')]
                      .every((s) => s.classList.contains('hidden'))""",
        arg=expect,
        timeout=60_000,
    )


def _no_horizontal_scroll(page: Page) -> bool:
    return page.evaluate("() => document.documentElement.scrollWidth <= window.innerWidth + 1")


def test_one_paste_extracts_every_link_into_its_own_card(page: Page, media: dict[str, str]) -> None:
    assert page.locator("#results-empty").is_visible()

    _extract(page, media["sample.mp4"], media["big.mp4"], media["gallery.html"], expect=3)
    assert page.locator("#results-empty").is_hidden()
    assert page.input_value("#url-input") == ""
    assert all(t.strip() for t in page.locator(".extraction-title").all_text_contents())
    # The gallery is the one that comes back as a playlist.
    assert page.locator(".playlist-head").count() == 1

    # A link that cannot be extracted must not take the others down with it:
    # that isolation is the whole reason the fan-out is per-URL.
    page.fill("#url-input", "http://127.0.0.1:9/nope")
    page.click("#extract-button")
    page.wait_for_selector(".extraction.is-error", timeout=60_000)
    assert page.locator(".extraction").count() == 4
    assert page.locator(".extraction.is-error").count() == 1

    page.locator(".extraction.is-error .extraction-dismiss").click()
    page.wait_for_function("() => document.querySelectorAll('.extraction').length === 3")


def test_downloads_is_a_right_column_on_a_wide_screen(page: Page, media: dict[str, str]) -> None:
    _extract(page, media["sample.mp4"], expect=1)
    main_box = page.locator("main").bounding_box()

    page.locator(".video-card").first.locator(".download-one").click()
    page.wait_for_selector("#downloads:not(.hidden)", timeout=15_000)
    page.wait_for_timeout(400)

    panel = page.locator("#downloads").bounding_box()
    assert panel["x"] >= main_box["x"] + main_box["width"] - 1, (main_box, panel)
    assert page.eval_on_selector("#downloads", "e => getComputedStyle(e).position") != "fixed"
    assert _no_horizontal_scroll(page)


def test_rename_survives_the_poll_loop_and_lands_on_disk(
    page: Page, media: dict[str, str], download_dir: Path
) -> None:
    wanted = f"renamed-{uuid.uuid4().hex[:8]}"

    _extract(page, media["slow.mp4"], expect=1)
    page.locator(".video-card").first.locator(".download-one").click()
    page.wait_for_selector(".job", timeout=15_000)
    page.wait_for_function(
        """() => [...document.querySelectorAll('.job-chip')]
                 .some((c) => c.textContent.trim() === 'downloading')""",
        timeout=60_000,
    )

    # Mid-download: there is no stable file yet, so this only records the wish.
    page.locator(".job-rename-open").first.click()
    page.wait_for_selector(".job-rename:not(.hidden)", timeout=5_000)
    page.fill(".job-rename-input", wanted)
    # renderJob() rewrites the title row every 750ms while a job is active.
    # Outlast several ticks: without the editing guard the field is cleared.
    page.wait_for_timeout(2_400)
    assert page.input_value(".job-rename-input") == wanted
    # The throttled response is what makes those ticks the *active* 750ms ones.
    assert page.locator(".job-chip").first.text_content().strip() == "downloading"

    page.locator(".job-rename-save").click()
    # A `.hidden` element is never "visible", so wait on the class itself.
    page.wait_for_function(
        "() => document.querySelector('.job-rename').classList.contains('hidden')",
        timeout=10_000,
    )
    page.wait_for_function(
        """() => [...document.querySelectorAll('.job-chip')]
                 .some((c) => c.textContent.trim() === 'completed')""",
        timeout=120_000,
    )
    page.wait_for_timeout(600)

    assert wanted in page.locator(".job-title").first.text_content()
    on_disk = list(download_dir.rglob(f"{wanted}.*"))
    assert len(on_disk) == 1, list(download_dir.rglob("*"))
    assert on_disk[0].stat().st_size == SLOW_BYTES

    # Renaming again, now that the job is done, moves the real file.
    again = f"{wanted}-again"
    page.locator(".job-rename-open").first.click()
    page.wait_for_selector(".job-rename:not(.hidden)", timeout=5_000)
    page.fill(".job-rename-input", again)
    page.locator(".job-rename-save").click()
    page.wait_for_function(
        "(n) => document.querySelector('.job-title').textContent.includes(n)",
        arg=again,
        timeout=10_000,
    )
    assert not on_disk[0].exists()
    assert (on_disk[0].parent / f"{again}{on_disk[0].suffix}").exists()

    # And a name that would escape the download directory is refused inline,
    # rather than being sent and 500ing somewhere further down.
    page.locator(".job-rename-open").first.click()
    page.wait_for_selector(".job-rename:not(.hidden)", timeout=5_000)
    page.fill(".job-rename-input", "../escape")
    page.locator(".job-rename-save").click()
    page.wait_for_selector(".job-rename-error:not(.hidden)", timeout=8_000)
    assert "path" in page.locator(".job-rename-error").first.text_content().lower()


def test_clipboard_fills_an_empty_input_once_permission_is_granted(
    browser, base_url: str, errors: list[str], media: dict[str, str]
) -> None:  # noqa: ANN001
    """The silent auto-fill path. Chrome-only by design — see app.js."""
    page = _new_page(
        browser,
        base_url,
        errors,
        viewport={"width": 1440, "height": 900},
        permissions=["clipboard-read", "clipboard-write"],
    )
    try:
        assert page.locator("#paste-button").is_visible()
        page.evaluate("(url) => navigator.clipboard.writeText(url)", media["sample.mp4"])

        page.click("#url-input")
        page.wait_for_function(
            "(url) => document.getElementById('url-input').value === url",
            arg=media["sample.mp4"],
            timeout=5_000,
        )

        # Never clobber what the user has already typed.
        typed = "http://example.invalid/typed"
        page.fill("#url-input", typed)
        page.click("#url-input")
        page.wait_for_timeout(500)
        assert page.input_value("#url-input") == typed
    finally:
        page.context.close()


def test_mobile_layout_fits_the_viewport(phone: Page, media: dict[str, str]) -> None:
    assert _no_horizontal_scroll(phone), phone.evaluate(
        "() => [document.documentElement.scrollWidth, window.innerWidth]"
    )
    # Under 16px, iOS zooms the page on focus and never zooms back out.
    font_size = phone.eval_on_selector(
        "#url-input", "e => parseFloat(getComputedStyle(e).fontSize)"
    )
    assert font_size >= 16, font_size
    taps = phone.eval_on_selector_all(
        "#extract-button, #settings-toggle",
        "els => els.map((e) => e.getBoundingClientRect().height)",
    )
    assert taps and all(h >= 44 for h in taps), taps

    _extract(phone, media["sample.mp4"], expect=1)
    phone.locator(".video-card").first.locator(".download-one").click()
    phone.wait_for_selector("#downloads:not(.hidden)", timeout=15_000)
    phone.wait_for_timeout(400)

    assert phone.eval_on_selector("#downloads", "e => getComputedStyle(e).position") == "fixed"
    assert _no_horizontal_scroll(phone), phone.evaluate(
        "() => [document.documentElement.scrollWidth, window.innerWidth]"
    )
    buttons = phone.eval_on_selector_all(
        ".job-buttons button:not(.hidden)",
        "els => els.map((e) => e.getBoundingClientRect().height)",
    )
    assert buttons and all(h >= 40 for h in buttons), buttons


def test_settings_panel_fits_a_phone(phone: Page) -> None:
    """The settings grid was the other thing wide enough to overflow 390px."""
    phone.click("#settings-toggle")
    phone.wait_for_selector("#settings-panel:not(.hidden)")
    assert _no_horizontal_scroll(phone), phone.evaluate(
        "() => [document.documentElement.scrollWidth, window.innerWidth]"
    )
