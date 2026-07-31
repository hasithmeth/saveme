# Changelog

Notable changes per release. Versions follow the tag pushed to build them; the
tag must match `__version__` in `src/saveme/__init__.py`.

## 0.1.4

- App icon: a clapperboard with a download arrow, generated for all platforms
  from a single hand-edited SVG.
- Disclaimer, third-party licence notes, and a tip link in the README, the app's
  settings panel, and the release notes.

## 0.1.3

- **Auto shutdown.** The packaged app quits a few seconds after the last browser
  tab closes, and a Quit button was added to the top bar. A running download
  always holds it open — closing the window mid-download lets the download
  finish first. Off by default when running from source, and always off under an
  externally managed uvicorn.
- Fixed a flaky grace-period assertion in the lifecycle tests.

## 0.1.2

- Multiple URLs at once, one per line, each extracted independently so a dead
  link takes nothing else down with it.
- Rename any download — while it is still running, or after it has finished.
- Paste button and click-to-paste in the URL box, where the browser allows it.
- Responsive layout: the downloads panel is a right-hand column on a wide screen
  and a bottom sheet on a narrow one.
- An opt-in `Host` allowlist for reaching saveme from another device on your
  network.
- The Linux release is built inside manylinux and frozen against a
  shared-library Python, which fixes the build and pins the glibc floor at 2.28
  (Debian 10+, RHEL 8+) rather than whatever the runner image ships.
- The test suite passes on Windows.

## 0.1.0

First release. Local FastAPI server plus a no-build-step frontend over yt-dlp:
URL extraction, playlist and channel listing, a job queue with live progress,
quality presets and audio extraction, a download-directory jail, Origin and Host
checks, and self-contained desktop builds for Windows, macOS and Linux.
