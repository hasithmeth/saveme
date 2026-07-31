#!/usr/bin/env python3
"""Fetch the pinned ffmpeg + ffprobe pair for one target into a staging directory.

Run before PyInstaller; the spec refuses to build without the result.

Stdlib only and no project imports, so this works before `uv sync` and inside a
bare manylinux container.

    python packaging/fetch_ffmpeg.py --target linux-x64
    python packaging/fetch_ffmpeg.py --target macos-arm64 --refresh   # re-pin
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MANIFEST = ROOT / "packaging" / "ffmpeg.lock.json"
PLACEHOLDER = "REPLACE_ME"
CHUNK = 1 << 20

TARGETS = ("linux-x64", "macos-arm64", "macos-x64", "windows-x64")


def download(url: str, dest: Path) -> str:
    """Stream to disk, returning the SHA256 of what actually arrived."""
    digest = hashlib.sha256()
    request = urllib.request.Request(url, headers={"User-Agent": "saveme-build"})
    with urllib.request.urlopen(request, timeout=300) as response, dest.open("wb") as out:
        while chunk := response.read(CHUNK):
            digest.update(chunk)
            out.write(chunk)
    return digest.hexdigest()


def stage(target: str, dest: Path, *, refresh: bool) -> list[tuple[str, str]]:
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    if target not in manifest["targets"]:
        sys.exit(f"unknown target {target!r}; expected one of {', '.join(TARGETS)}")

    spec = manifest["targets"][target]
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True)

    resolved: list[tuple[str, str]] = []
    with tempfile.TemporaryDirectory() as tmp:
        for entry in spec["files"]:
            url, name = entry["url"], entry["install_as"]
            print(f"-> {url}", flush=True)
            blob = Path(tmp) / name
            actual = download(url, blob)

            expected = entry.get("sha256", PLACEHOLDER)
            if refresh or expected == PLACEHOLDER:
                print(f"   sha256 {actual}", flush=True)
            elif actual != expected:
                sys.exit(
                    f"\nchecksum mismatch for {url}\n"
                    f"  expected {expected}\n"
                    f"  actual   {actual}\n\n"
                    "Upstream replaced the asset, or the download was tampered with.\n"
                    "Re-pin deliberately with --refresh after checking the source; do "
                    "not paste the new digest in blind."
                )
            resolved.append((name, actual))
            shutil.move(str(blob), str(dest / name))

    return resolved


def make_executable(dest: Path) -> None:
    """The exec bit has to be right here.

    The spec ships these through PyInstaller's `binaries=`, which preserves
    whatever mode it finds (unlike `datas=`, which normalises to 0644). Get it
    wrong and the shipped binary is unrunnable on macOS and Linux -- and
    `shutil.which` cannot see it either, since it tests os.access(X_OK).
    """
    for path in dest.iterdir():
        if path.is_file():
            path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def clear_quarantine(dest: Path) -> None:
    """Strip macOS extended attributes.

    urllib does not set the quarantine flag, but a stray xattr from any source
    survives into the .app and makes Gatekeeper reject the whole bundle.
    """
    if sys.platform != "darwin":
        return
    subprocess.run(  # noqa: S603
        ["/usr/bin/xattr", "-c", *(str(p) for p in dest.iterdir())],
        check=False,
    )


def verify_runs(dest: Path) -> None:
    """Execute both binaries before the build ever touches them."""
    suffix = ".exe" if os.name == "nt" else ""
    for stem in ("ffmpeg", "ffprobe"):
        exe = dest / f"{stem}{suffix}"
        if not exe.is_file():
            sys.exit(f"{exe} was not produced")
        try:
            result = subprocess.run(  # noqa: S603
                [str(exe), "-version"],
                capture_output=True,
                text=True,
                timeout=60,
                check=True,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            sys.exit(f"{exe} did not run: {exc}")
        print(f"   {result.stdout.splitlines()[0]}", flush=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target", required=True, choices=TARGETS)
    parser.add_argument("--dest", default="packaging/ffmpeg")
    parser.add_argument(
        "--refresh",
        action="store_true",
        help="print the digests instead of enforcing them, for re-pinning",
    )
    args = parser.parse_args(argv)

    dest = (ROOT / args.dest).resolve() if not Path(args.dest).is_absolute() else Path(args.dest)

    resolved = stage(args.target, dest, refresh=args.refresh)
    make_executable(dest)
    clear_quarantine(dest)

    # A Windows binary cannot be executed on a Linux runner, and vice versa;
    # each target is fetched on its own native runner, so this normally runs.
    native = {
        "linux-x64": sys.platform.startswith("linux"),
        "macos-arm64": sys.platform == "darwin",
        "macos-x64": sys.platform == "darwin",
        "windows-x64": os.name == "nt",
    }[args.target]
    if native:
        verify_runs(dest)
    else:
        print(f"   (not verifying {args.target} binaries on {sys.platform})", flush=True)

    print(f"\nstaged in {dest}")
    if args.refresh:
        print("\nPaste into packaging/ffmpeg.lock.json:")
        for name, digest in resolved:
            print(f'  {name}: "{digest}"')
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
