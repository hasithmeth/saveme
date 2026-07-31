Self-contained builds of saveme __VERSION__. **No Python, no yt-dlp, no ffmpeg to
install** — download, unpack, run.

| Platform | Download |
|---|---|
| Windows 10/11 (64-bit) | `saveme-__VERSION__-windows-x64.zip` |
| macOS, Apple Silicon | `saveme-__VERSION__-macos-arm64.zip` |
| macOS, Intel | `saveme-__VERSION__-macos-x64.zip` |
| Linux (x86_64, glibc 2.28+) | `saveme-__VERSION__-linux-x64.tar.gz` |

Verify a download against `SHA256SUMS.txt`.

## First run

These builds are **not code-signed** — that needs paid certificates from Apple
and Microsoft. Both systems will warn you the first time. Here is how to get
past it, and what you are trusting.

**macOS.** The app is ad-hoc signed, which is the minimum that will execute at
all on Apple Silicon. Combined with the quarantine flag your Mac sets on any
download, the message you get is *"saveme is damaged and can't be opened"* —
that is Gatekeeper's wording for unsigned, **not** a corrupt download. Clear the
flag once:

```sh
xattr -dr com.apple.quarantine /path/to/saveme.app
```

Then open it normally. Alternatively: System Settings → Privacy & Security →
*Open Anyway*. (Right-click → Open no longer works reliably on macOS 15+.)

The first launch takes about ten seconds while Gatekeeper hashes the bundle.
Later launches are immediate.

saveme runs as a background app with no dock icon, because its whole UI is the
browser tab it opens. To stop it, quit `saveme` from Activity Monitor.

**Windows.** SmartScreen shows "Windows protected your PC" → **More info** →
**Run anyway**. Defender occasionally quarantines unsigned PyInstaller
executables as a heuristic false positive; if that happens, add an exclusion
rather than re-downloading.

**Linux.** Unpack and run:

```sh
tar -xzf saveme-__VERSION__-linux-x64.tar.gz
./saveme-__VERSION__-linux-x64/saveme/saveme
```

Opening a browser automatically needs `xdg-utils`; without it the URL is printed
instead.

## What's in the box

CPython 3.11, yt-dlp, a static ffmpeg + ffprobe pair, and the web UI. Downloads
go to `~/Downloads/saveme` by default and the folder is changeable from the
settings panel.

saveme binds `127.0.0.1` only and has no authentication — it is meant for the
machine it runs on.

## Licences

saveme is MIT. The bundled ffmpeg and ffprobe are separate GPL-licensed
programs that saveme runs as external processes and does not link against; their
licence text and a written source offer are in `licenses/` inside the archive.

## Keeping extractors current

A packaged build pins the yt-dlp version it shipped with, and sites break
extractors constantly. If a URL stops working, grab a newer release — one is
built automatically each month. The settings panel shows which yt-dlp version
your copy has.
