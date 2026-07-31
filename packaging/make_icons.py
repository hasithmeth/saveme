"""Build the platform icon files from the one SVG the app already ships.

    uv sync --group ui           # the renderer is headless Chromium
    python packaging/make_icons.py

`src/saveme/static/icon.svg` is the single source: the browser tab uses it
directly, and this script bakes it into the two container formats PyInstaller
needs (`saveme.ico` for Windows, `saveme.icns` for the macOS bundle). Both
outputs are committed, so a normal build never has to run this — re-run it only
after editing the SVG.

Chromium does the rasterising because it is already a dev dependency and it
renders the SVG exactly the way the browser tab will. ICO and ICNS are both
just PNG containers, so the packing is stdlib struct work rather than another
image library.
"""

from __future__ import annotations

import argparse
import struct
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SVG = ROOT / "src" / "saveme" / "static" / "icon.svg"
OUT_DIR = ROOT / "packaging" / "icons"

# Windows Explorer picks per-view sizes out of the ICO; 256 is what the modern
# shell actually shows, the small ones keep the taskbar and alt-tab crisp.
ICO_SIZES = (16, 32, 48, 64, 128, 256)

# OSType -> pixel size. These six are the PNG-based types every macOS since
# 10.7 understands; the older mask-based ones are not worth carrying.
ICNS_TYPES = (
    (b"ic11", 32),  # 16pt @2x
    (b"ic12", 64),  # 32pt @2x
    (b"ic07", 128),
    (b"ic08", 256),
    (b"ic09", 512),
    (b"ic10", 1024),  # 512pt @2x
)


def render(sizes: set[int], *, browser: str | None) -> dict[int, bytes]:
    """Rasterise the SVG at each size, returning PNG bytes per size."""
    try:
        from playwright.sync_api import sync_playwright
    except ModuleNotFoundError:  # pragma: no cover - developer-facing path
        raise SystemExit(
            "playwright is missing. Install the UI group first:\n"
            "  uv sync --group ui && uv run playwright install chromium"
        ) from None

    svg = SVG.read_text(encoding="utf-8")
    out: dict[int, bytes] = {}
    with sync_playwright() as p:
        launched = p.chromium.launch(executable_path=browser)
        try:
            for size in sorted(sizes):
                page = launched.new_page(viewport={"width": size, "height": size})
                # A wrapper document, not the SVG itself: an SVG loaded as a
                # document has no <body> to pin to the viewport, and Chromium
                # then centres it with a scrollbar-sized offset.
                page.set_content(
                    "<body style='margin:0'>"
                    + svg.replace(
                        "<svg ",
                        f"<svg width='{size}' height='{size}' style='display:block' ",
                        1,
                    )
                    + "</body>"
                )
                out[size] = page.screenshot(omit_background=True)
                page.close()
        finally:
            launched.close()
    return out


def pack_ico(pngs: dict[int, bytes]) -> bytes:
    """ICONDIR + one ICONDIRENTRY per size, each pointing at embedded PNG data."""
    sizes = sorted(pngs)
    header = struct.pack("<HHH", 0, 1, len(sizes))  # reserved, type=icon, count
    offset = len(header) + 16 * len(sizes)
    entries, body = b"", b""
    for size in sizes:
        data = pngs[size]
        entries += struct.pack(
            "<BBBBHHII",
            size if size < 256 else 0,  # 0 means 256 in a byte-wide field
            size if size < 256 else 0,
            0,  # palette size, 0 for truecolour
            0,  # reserved
            1,  # colour planes
            32,  # bits per pixel
            len(data),
            offset,
        )
        body += data
        offset += len(data)
    return header + entries + body


def pack_icns(pngs: dict[int, bytes]) -> bytes:
    """'icns' magic, total length, then a type/length/PNG record per variant."""
    body = b""
    for ostype, size in ICNS_TYPES:
        data = pngs[size]
        body += ostype + struct.pack(">I", len(data) + 8) + data
    return b"icns" + struct.pack(">I", len(body) + 8) + body


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument(
        "--browser",
        help="Path to a Chromium executable, if Playwright's own copy is elsewhere.",
    )
    args = ap.parse_args()

    if not SVG.is_file():
        raise SystemExit(f"{SVG} is missing")

    pngs = render(set(ICO_SIZES) | {size for _, size in ICNS_TYPES}, browser=args.browser)

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    written = [
        (OUT_DIR / "saveme.ico", pack_ico({s: pngs[s] for s in ICO_SIZES})),
        (OUT_DIR / "saveme.icns", pack_icns(pngs)),
        # Handy for READMEs, release pages, and anything that cannot take an SVG.
        (OUT_DIR / "saveme-512.png", pngs[512]),
    ]
    for path, data in written:
        path.write_bytes(data)
        print(f"[make_icons] {path.relative_to(ROOT)} ({len(data):,} bytes)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
