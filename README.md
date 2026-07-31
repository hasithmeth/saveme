<p align="center">
  <img src="packaging/icons/saveme-512.png" alt="" width="128" height="128">
</p>

<h1 align="center">saveme</h1>

<p align="center">
  <a href="https://hasithmeth.github.io/saveme/"><strong>Website</strong></a> ·
  <a href="../../releases/latest"><strong>Download</strong></a> ·
  <a href="#using-it">Usage</a> ·
  <a href="#troubleshooting">Troubleshooting</a> ·
  <a href="https://ko-fi.com/hasithj">Tip jar</a>
</p>

<p align="center">
  <a href="../../actions/workflows/ci.yml"><img src="https://github.com/hasithmeth/saveme/actions/workflows/ci.yml/badge.svg" alt="CI status"></a>
  <a href="../../releases/latest"><img src="https://img.shields.io/github/v/release/hasithmeth/saveme?display_name=tag" alt="Latest release"></a>
  <img src="https://img.shields.io/badge/license-MIT-blue" alt="MIT licence">
  <img src="https://img.shields.io/badge/python-3.11%2B-blue" alt="Python 3.11+">
  <img src="https://img.shields.io/badge/platforms-Windows%20%7C%20macOS%20%7C%20Linux-lightgrey" alt="Windows, macOS, Linux">
</p>

A local-first video downloader built on [yt-dlp](https://github.com/yt-dlp/yt-dlp).
Paste a URL — or several, one per line — see what's there, click download.
Playlists and channels are listed entry by entry so you can grab one video or
all of them.

It runs entirely on your machine and binds to loopback by default. Nothing leaves
your computer except the requests yt-dlp makes to the site you asked about.

---

## ☕ Found it useful? Leave a tip

saveme is free, open source, and has no ads, no telemetry, and no paid tier. If
it saved you some time, a coffee is the whole business model:

> ### ☕ **[ko-fi.com/hasithj](https://ko-fi.com/hasithj)**

Entirely optional — everything works the same either way.

---

## Disclaimer

⚠️ **saveme downloads nothing by itself. It is a convenience wrapper, nothing
more.**

Every part of the job that actually matters is done by other people's software:

- **[yt-dlp](https://github.com/yt-dlp/yt-dlp)** finds the media, picks formats,
  and performs every network request and every byte of the download.
- **[ffmpeg / ffprobe](https://ffmpeg.org/)** merge streams and convert audio.
- FastAPI, uvicorn, pydantic and friends serve the page you click on.

What saveme adds is a local web page, a job queue, and some filename and path
handling around yt-dlp's Python API. That's it. Practical consequences:

- **Site support is not ours.** Which sites work, which formats exist, and when
  an extractor breaks are all decided upstream. If a URL fails, it is almost
  always yt-dlp — update it (see [Keeping yt-dlp current](#keeping-yt-dlp-current))
  and report extraction bugs to the
  [yt-dlp issue tracker](https://github.com/yt-dlp/yt-dlp/issues), not here.
- **No affiliation.** This project is not affiliated with, endorsed by, or
  supported by yt-dlp, the FFmpeg project, or any website you point it at. All
  trademarks belong to their owners.
- **Upstream terms apply.** The bundled third-party components keep their own
  licences — see [THIRD_PARTY_LICENSES.md](THIRD_PARTY_LICENSES.md).

### You are responsible for what you download

saveme does not inspect, filter, judge, or restrict the URLs you give it. It
takes what you type and hands it to yt-dlp.

- **You** are solely responsible for making sure you have the right to download
  a given file, and for complying with the site's terms of service, copyright
  law, and any other law that applies where you are.
- Downloading copyrighted material without permission may be illegal in your
  jurisdiction. Deciding that is your job, not this program's.
- Do not use saveme to infringe copyright, breach a contract, or circumvent
  access controls.

### No warranty, no liability

saveme is provided **"as is"**, without warranty of any kind, express or
implied, as stated in the [MIT licence](LICENSE). To the maximum extent
permitted by law, the authors and contributors are **not liable** for anything
that follows from using it — including lost, corrupted, or overwritten files,
a filled disk, banned or suspended accounts on any site, exposure caused by
running it on an untrusted network, damages of any kind, or any legal
consequence of what you chose to download.

Using this software means you accept all of that risk yourself.

---

## Download

Prebuilt, **completely self-contained** — no Python, no yt-dlp, no ffmpeg to
install. Grab the archive for your platform from the
[latest release](../../releases/latest), unpack it, and run it.

| Platform | File | Needs |
|---|---|---|
| Windows 10/11 (64-bit) | `saveme-<version>-windows-x64.zip` | — |
| macOS, Apple Silicon | `saveme-<version>-macos-arm64.zip` | macOS 11+ |
| macOS, Intel | `saveme-<version>-macos-x64.zip` | macOS 11+ |
| Linux (x86_64) | `saveme-<version>-linux-x64.tar.gz` | glibc 2.28+ |

Check your download against `SHA256SUMS.txt` in the release.

### First run: getting past the security warning

These builds are **not code-signed** — that requires paid certificates from
Apple and Microsoft. Both systems will warn you the first time.

**macOS.** The app is ad-hoc signed, which is the minimum that will run at all
on Apple Silicon. Together with the quarantine flag macOS puts on any download,
the message you get is *"saveme is damaged and can't be opened"*. That is
Gatekeeper's wording for unsigned — **not** a corrupt download. Clear the flag
once:

```sh
xattr -dr com.apple.quarantine /path/to/saveme.app
```

Or: System Settings → Privacy & Security → **Open Anyway**. (Right-click → Open
stopped working reliably on macOS 15.)

First launch takes ~10 seconds while Gatekeeper hashes the bundle; after that
it's instant. saveme has no dock icon — its UI is the browser tab it opens — so
quit it from Activity Monitor.

**Windows.** SmartScreen shows "Windows protected your PC" → **More info** →
**Run anyway**. Defender sometimes quarantines unsigned PyInstaller executables
as a heuristic false positive; add an exclusion rather than re-downloading.

**Linux.**

```sh
tar -xzf saveme-<version>-linux-x64.tar.gz
./saveme-<version>-linux-x64/saveme/saveme
```

Opening a browser automatically needs `xdg-utils`; without it the URL is
printed instead.

### What's inside

CPython 3.11, yt-dlp, a static ffmpeg + ffprobe pair, and the web UI — around
300 MB unpacked, most of it ffmpeg. The settings panel shows which yt-dlp and
ffmpeg versions your copy has.

A packaged build **pins** its yt-dlp version, and sites break extractors
constantly. If a URL stops working, download a newer release — one is built
automatically each month. (Running from source, `uv lock --upgrade-package
yt-dlp` fixes it immediately.)

Logs go to `%LOCALAPPDATA%\saveme\saveme.log`, `~/Library/Logs/saveme/`, or
`~/.local/state/saveme/`. A `.env` placed next to the executable is read too.

The bundled ffmpeg is GPL-3.0-or-later; saveme is MIT and runs it as a separate
process rather than linking it. See [THIRD_PARTY_LICENSES.md](THIRD_PARTY_LICENSES.md)
and the `licenses/` folder inside each archive.

---

## Running from source

Prefer this if you want to upgrade yt-dlp yourself, or you're developing.

## Requirements

- **Python 3.11+**
- **[uv](https://docs.astral.sh/uv/)** (or pip, see below)
- **ffmpeg** — needed to merge separate video and audio streams, and for MP3/M4A
  conversion. Without it, video downloads still work but quality is capped at
  whatever pre-merged format the site offers (often 360p or 720p), and the audio
  presets are unavailable.

| Platform | Command |
|---|---|
| Debian/Ubuntu | `sudo apt update && sudo apt install -y ffmpeg` |
| macOS | `brew install ffmpeg` |
| Windows | `winget install Gyan.FFmpeg` (or `choco install ffmpeg`) |
| No admin rights | Use the [prebuilt download](#download) — it bundles ffmpeg |

`uv sync --extra ffmpeg` is a third option: it installs `imageio-ffmpeg`, which
bundles a static `ffmpeg` binary. Note it does **not** ship `ffprobe`, which
yt-dlp uses for some format detection, so that setup is slightly degraded.
`/api/health` reports which one you have.

## Install and run

```sh
git clone <your-fork> saveme && cd saveme
uv sync
uv run saveme
```

Then open <http://127.0.0.1:8765>.

```sh
uv run saveme --port 9000 --download-dir ~/Videos --open
uv run saveme --reload            # development
uv run uvicorn saveme.app:app     # if you prefer driving uvicorn directly
python -m saveme                  # equivalent to `saveme`
```

### Windows

Everything above works unchanged; `~/Downloads/saveme` resolves to
`C:\Users\<you>\Downloads\saveme`. Two things differ:

- **Paths are capped at 260 characters** unless long paths are enabled in the
  registry. saveme shortens filenames to fit, but a deeply nested download
  directory plus a long playlist title can still overflow — if you see a
  "path too long" error, pick a shorter download directory.
- **Each drive is its own root.** To save to `D:\Media`, set
  `SAVEME_DOWNLOAD_ROOT=D:\` as well as `SAVEME_DOWNLOAD_DIR` (see the jail note
  under Security).

## Auto shutdown

The packaged app deliberately has no console window, so there is nothing to
press Ctrl-C in — and a server left running with no window, no tray icon, and
no dock icon can only be stopped from Task Manager or Activity Monitor. So it
behaves like a normal desktop app instead: **close the browser tab and saveme
quits**, a few seconds later. There is also a **Quit** button in the top bar
for stopping it while the tab is still open.

**How it decides.** The open page holds a WebSocket to the server, and that
socket — not a request timer — is what "someone is using this" means. When the
last one closes, a grace period starts (15 s by default); if nothing reopens it
and no download is running when the timer expires, the process exits.

Three things follow from that:

- **It will not abandon a download.** Close the window mid-download and the
  download finishes first. The clock is held while the queue is busy and
  restarts when it drains, so the last job finishing never trips an instant
  exit.
- **It will not quit because you switched tabs or slept the machine.** A
  backgrounded tab stops polling but keeps its socket, so hiding a tab is never
  mistaken for closing it.
- **It will not linger if the browser never opened.** The clock also starts at
  launch, so a build that failed to reach a browser — wrong port, no
  `xdg-utils` — exits on its own rather than sitting there forever.

**When it is on.** Only in the packaged builds by default. Run from source
(`uv run saveme`), auto shutdown is off, because a terminal-launched server is
usually meant to outlive any particular browser tab — close the tab and it
keeps running; Ctrl-C stops it. Under an externally managed uvicorn
(`uv run uvicorn saveme.app:app`) it stays off no matter what you set, since
saveme does not own that process; the Quit button is hidden there too.

| Variable | Default | Meaning |
|---|---|---|
| `SAVEME_EXIT_WHEN_IDLE` | on in the packaged app, off from source | Turn auto shutdown on or off explicitly. |
| `SAVEME_IDLE_EXIT_GRACE_SECONDS` | `15` | Seconds to wait after the last tab closes. |

```sh
SAVEME_EXIT_WHEN_IDLE=true SAVEME_IDLE_EXIT_GRACE_SECONDS=60 uv run saveme
```

Put the same lines in a `.env` next to the executable to change it for a
packaged build — for example `SAVEME_EXIT_WHEN_IDLE=false` to keep it running
after the tab closes (remember it then has to be killed from Task Manager or
Activity Monitor).

## Using it

**Several links at once.** The URL box is a text area: paste a block of links,
one per line, and press Extract. Each one is fetched independently and gets its
own card, so a link that fails takes nothing else with it — dismiss the card
with the × and the rest stay. Three run at a time; the others queue.

**Paste.** The Paste button reads the clipboard in one deliberate gesture.
Clicking an empty URL box also fills it automatically, but only in browsers that
can be asked for standing clipboard permission (Chrome and Edge) and only once
you have granted it — Firefox and Safari show their own paste confirmation
instead of allowing silent reads, and over plain HTTP the clipboard API is not
available at all. Ordinary Ctrl/Cmd+V always works.

**Renaming.** Every download has a Rename button. Name it while it is still
running and the name is applied when the file is finished — mid-download there
is no single file to rename, only whatever streams and `.part` files yt-dlp is
juggling. Rename an already-finished download and the file moves immediately.
The extension is kept from the original file either way, and a name that would
escape the download directory is rejected.

**On a phone.** The layout adapts: above 1100px wide the downloads panel is a
column on the right, below that it becomes a sheet along the bottom. See
[Reaching it from your phone](#reaching-it-from-your-phone) for what it takes to
actually load it over the network.

### Reaching it from your phone

saveme binds loopback, and it also checks the `Host` header against an
allowlist — so simply listening on another interface is not enough; a phone
pointed at `http://192.168.1.20:8765` still gets `403 forbidden_host`. That
check is what stops a hostile website from rebinding DNS onto your machine, so
it is never wildcarded. Opt in with the address you will actually type:

```sh
SAVEME_HOST=192.168.1.20 uv run saveme
```

Binding the LAN address allowlists it at the same time. If you would rather
listen on every interface, `0.0.0.0` is not a `Host` header any browser sends,
so name the addresses separately:

```sh
SAVEME_HOST=0.0.0.0 SAVEME_EXTRA_ALLOWED_HOSTS='["192.168.1.20"]' uv run saveme
```

Hostnames only, without the port — the port is matched from `SAVEME_PORT`.

**This puts an unauthenticated file-writing service on your network.** Everyone
on that Wi-Fi can queue downloads onto your disk. Do it on a network you
control, and stop the server afterwards.

## Configuration

Every setting is an environment variable prefixed `SAVEME_`, readable from a
`.env` file in the working directory. Copy `.env.example` to `.env` to start.

| Variable | Default | Meaning |
|---|---|---|
| `SAVEME_HOST` | `127.0.0.1` | Bind address. Leave on loopback. |
| `SAVEME_PORT` | `8765` | Port. |
| `SAVEME_DOWNLOAD_DIR` | `~/Downloads/saveme` | Where files are saved. |
| `SAVEME_DOWNLOAD_ROOT` | `~` | Jail: the download directory must live under this. |
| `SAVEME_MAX_CONCURRENT_DOWNLOADS` | `2` | Parallel downloads (1–8). |
| `SAVEME_DEFAULT_PRESET` | `best` | Default quality preset. |
| `SAVEME_PLAYLIST_ENTRY_LIMIT` | `500` | Max entries listed from a playlist. |
| `SAVEME_JOB_RETENTION_HOURS` | `24` | How long finished jobs stay in the list. |
| `SAVEME_CONCURRENT_FRAGMENT_DOWNLOADS` | `1` | Parallel fragments per download. |
| `SAVEME_COOKIES_FILE` | — | Netscape-format cookies for logged-in sites. |
| `SAVEME_COOKIES_FROM_BROWSER` | — | e.g. `firefox`, `chrome:Default`. |
| `SAVEME_ALLOWED_URL_SCHEMES` | `["http","https"]` | JSON array. |
| `SAVEME_EXTRA_ALLOWED_HOSTS` | `[]` | JSON array of extra hostnames to accept, e.g. `["192.168.1.20"]`. |
| `SAVEME_IMPERSONATE` | `auto` | Browser to impersonate: `auto`, `off`, or a target like `chrome:windows-10`. |
| `SAVEME_FFMPEG_LOCATION` | — | Path to the ffmpeg binary or its directory. |
| `SAVEME_ALLOW_RUNTIME_CONFIG` | `true` | Allow editing settings from the UI. |
| `SAVEME_RUNTIME_CONFIG_PATH` | `~/.config/saveme/runtime.json` | Where UI edits persist. |
| `SAVEME_EXIT_WHEN_IDLE` | on in the packaged app | Quit once the last browser tab closes — see [Auto shutdown](#auto-shutdown). |
| `SAVEME_IDLE_EXIT_GRACE_SECONDS` | `15` | How long to wait before quitting. |
| `SAVEME_LOG_LEVEL` | `INFO` | |

Complex values need JSON syntax, e.g.
`SAVEME_ALLOWED_URL_SCHEMES=["http","https"]`.

### Precedence

Highest wins:

1. **Runtime overlay** — what you saved in the UI settings panel, stored in
   `runtime.json`. Only `download_dir` and `default_preset` can be set this way.
2. **Environment / `.env`**
3. **Built-in defaults**

The overlay wins because it is the most recent thing you explicitly asked for —
otherwise clicking Save would appear to do nothing if you had also set
`SAVEME_DOWNLOAD_DIR`. The settings panel shows where each value came from, and
"Reset to environment default" drops it from the overlay.

`max_concurrent_downloads` is deliberately *not* runtime-editable: changing it
requires rebuilding the worker pool, so it takes a restart.

## Format presets

| Preset | yt-dlp selector | Needs ffmpeg |
|---|---|---|
| Best (video + audio) | `bv*+ba/b` | To merge — otherwise falls back to pre-merged |
| 1080p | `bv*[height<=?1080]+ba/b[height<=?1080]/bv*+ba/b` | Same |
| 720p | `bv*[height<=?720]+ba/b[height<=?720]/bv*+ba/b` | Same |
| Audio (MP3) | `ba/b` + `FFmpegExtractAudio` | **Yes** |
| Audio (M4A) | `ba[ext=m4a]/ba/b` + `FFmpegExtractAudio` | **Yes** |

The `<=?` comparisons are lenient: formats that do not report a height are kept
rather than filtered out, which avoids spurious "Requested format is not
available" errors on sites with unusual metadata.

## Authenticated sites

Some sites need a logged-in session. Export cookies with a browser extension
that writes Netscape format, then:

```sh
SAVEME_COOKIES_FILE=~/cookies.txt uv run saveme
```

**A cookies file grants access to your account.** Keep it out of version control
and treat it like a password.

`SAVEME_COOKIES_FROM_BROWSER=firefox` reads cookies directly from a browser
profile. Recent Chrome versions use App-Bound Encryption, which blocks this on
every platform — use a cookies file if it fails.

## Browser impersonation

Some sites do not look at your request headers so much as *how* your client
speaks TLS, and reject anything that does not look like a real browser. The
usual symptom is confusing: extraction succeeds and the video details appear,
then the download itself fails with **403**.

saveme impersonates a real browser by default (`SAVEME_IMPERSONATE=auto`),
which covers both the metadata requests and the media fetch. This needs the
`curl-cffi` backend, installed automatically with the rest of the dependencies.

```sh
SAVEME_IMPERSONATE=off             uv run saveme   # disable it
SAVEME_IMPERSONATE=chrome          uv run saveme   # pin a client
SAVEME_IMPERSONATE=chrome:windows-10 uv run saveme # pin client and OS
```

If the backend is unavailable, saveme logs a warning and carries on without
impersonation rather than refusing to start — most sites do not need it.

## Supported sites

saveme adds no allowlist and no blocklist of its own — site support is entirely
yt-dlp's. The build in this repository ships **1,752 site extractors**, covering
mainstream video platforms and their playlists and channels, social networks,
news sites and public broadcasters, music and podcast hosts, education and
conference platforms, live streams and VOD archives, and **adult tube sites**
(83 of the extractors are age-restricted). The authoritative list is
[yt-dlp's supported-sites page](https://github.com/yt-dlp/yt-dlp/blob/master/supportedsites.md).

Two things come up more on adult and other login-gated sites than anywhere else:

- **Content behind an account or an age gate** needs a cookies file — see
  [Authenticated sites](#authenticated-sites).
- **A 403 on the download although extraction worked** is TLS fingerprinting.
  Impersonation is on by default; pin a target if a site still refuses — see
  [Browser impersonation](#browser-impersonation).

Because saveme runs on your own machine with no analytics and no account, the
URLs you paste go from your browser to your own process to the site, and nowhere
else — unlike the web-based downloader sites, which see every one of them. What
you are permitted to download is still entirely your responsibility; see the
[Disclaimer](#disclaimer).

## Keeping yt-dlp current

Sites break extractors constantly. **If a URL that used to work stops working,
do this first:**

```sh
uv lock --upgrade-package yt-dlp && uv sync
```

The dependency has a floor but no upper bound on purpose — yt-dlp's calendar
versioning carries no breaking-change semantics, and a cap would just make the
app rot.

## Security notes

saveme has **no authentication**. Anything that can reach the port can queue
downloads and write files.

- It binds `127.0.0.1` by default. Do not expose it to a network you don't
  control. If you set a non-loopback host, it logs a warning.
- **Origin checks** reject cross-origin state-changing requests, so a website
  you happen to visit cannot drive your local instance.
- **Host header allowlist** blocks DNS rebinding, which an Origin check alone
  does not stop. `SAVEME_EXTRA_ALLOWED_HOSTS` widens it one exact host at a
  time — never a wildcard — for reaching saveme from a phone on your network.
- **The download-directory jail** (`SAVEME_DOWNLOAD_ROOT`) means the UI cannot
  be tricked into writing to `~/.ssh` or `~/.config/autostart`. Widen it only
  deliberately.
- Downloaded filenames come from remote metadata, so the final path is verified
  to be inside the download directory before a job reports success. Names you
  type into Rename go through the same containment check plus a sanitizer, since
  they bypass yt-dlp's own filename handling entirely.

There is no disk-space guard: a 500-entry playlist of 4K video will fill a
drive. `SAVEME_PLAYLIST_ENTRY_LIMIT` is the only backstop.

## Legal

Download only what you have the right to download, and respect each site's terms
of service. saveme is a wrapper around yt-dlp and ffmpeg, comes with no
warranty, and its authors take no responsibility for what you do with it — the
full terms are in the [Disclaimer](#disclaimer) and the
[MIT licence](LICENSE).

## Troubleshooting

| Symptom | Cause |
|---|---|
| Quality capped at 720p/360p | ffmpeg missing — the banner at the top of the UI says so |
| "Requested format is not available" | Try the Best preset; the site may not offer your cap |
| "Sign in to confirm you're not a bot" | Needs cookies — see Authenticated sites |
| 403 on download although extraction worked | The site fingerprints TLS; see Browser impersonation |
| "Impersonate target is not available" | The `curl-cffi` backend is missing — reinstall with `uv sync` |
| `403 forbidden_host` from a phone | The `Host` allowlist — see Reaching it from your phone |
| No Paste button in the URL bar | The clipboard API needs a secure context; plain-HTTP LAN has none |
| Playlist extraction is slow | Large channel; lower `SAVEME_PLAYLIST_ENTRY_LIMIT` |
| Downloads stuck at 100% | ffmpeg is merging or converting; the status shows which |
| Job list empty after restart | Jobs are in-memory only; the files on disk are unaffected |
| `.part` files in the download folder | An interrupted download; re-queueing the same URL resumes it |
| A playlist entry downloads the wrong video | The entry list is stale — re-extract so indices match |

## Development

Contributor setup, house style, and what belongs on this tracker versus yt-dlp's
are in [CONTRIBUTING.md](CONTRIBUTING.md). Security issues go through
[SECURITY.md](SECURITY.md) — privately, not a public issue. Release-by-release
changes are in [CHANGELOG.md](CHANGELOG.md).

```sh
uv sync --dev
uv run pytest              # offline suite
uv run pytest -m network   # hits the real internet; run after a yt-dlp bump
uv run ruff check
```

The browser tests drive the real UI and need a browser, so they live behind
their own marker and dependency group:

```sh
uv sync --group ui && uv run playwright install chromium
uv run pytest -m ui
```

They serve their own media over loopback, so they stay offline too. Set
`SAVEME_UI_CHROMIUM` if your chromium is somewhere Playwright does not look.

Architecture: `extractor.py` normalizes yt-dlp's info dicts into the Pydantic
models in `models.py` (each playlist entry carries a 1-based `playlist_index`,
because many extractors report the containing page as the URL of *every* entry
and the index is the only thing that identifies which one to fetch); `jobs.py` owns job state behind a lock and a dedicated
thread pool; `downloader.py` is the blocking download body that runs on those
worker threads and reports progress through yt-dlp's hooks; `api.py` exposes it
all and `static/` is a no-build-step vanilla frontend that polls `/api/jobs`.

Jobs are in-memory only — they do not survive a restart. The downloaded files
do, and yt-dlp resumes partial downloads, so re-queueing is cheap.

### Building the desktop artifacts yourself

```sh
uv sync --group build
python packaging/fetch_ffmpeg.py --target linux-x64   # or macos-arm64 / macos-x64 / windows-x64
uv run pyinstaller packaging/saveme.spec --noconfirm --clean
python packaging/smoke_test.py --binary dist/saveme/saveme
```

`packaging/ffmpeg.lock.json` pins the exact ffmpeg URLs and SHA-256 digests;
the fetch script refuses to proceed on a mismatch. Re-pin deliberately with
`--refresh`, which prints the new digests instead of enforcing the old ones.

Releases are cut by pushing a `v*` tag, which must match `__version__` in
`src/saveme/__init__.py` — `.github/workflows/release.yml` checks that before
building anything, then publishes a **draft** release for a human to test and
publish. `workflow_dispatch` builds all four platforms without tagging.

### The website

<https://hasithmeth.github.io/saveme/> is `docs/index.html` — one self-contained
file, no build step, no Jekyll. `.github/workflows/pages.yml` uploads `docs/`
verbatim whenever something in it changes on `main`. Open the file in a browser
to preview it.

The extractor counts quoted on that page and in [Supported sites](#supported-sites)
come from the pinned yt-dlp, so re-check them after a major bump:

```sh
uv run python -c "import yt_dlp.extractor as e; \
ies = list(e.list_extractor_classes()); print(len(ies), \
sum(1 for i in ies if (getattr(i, 'age_limit', 0) or 0) >= 18))"
```

### Icons

`src/saveme/static/icon.svg` is the only hand-edited icon: the browser tab
loads it directly, and everything else is generated from it.

```sh
uv sync --group ui && uv run playwright install chromium
python packaging/make_icons.py
```

That writes `packaging/icons/saveme.ico` (Windows executable), `saveme.icns`
(macOS bundle), and `saveme-512.png` (the one at the top of this file). All
three are committed, so a normal build never runs it — re-run it after editing
the SVG. The spec picks the icons up automatically and silently builds without
one if they are missing.

### Docker

Not provided, on purpose. The app's whole job is writing files to a directory on
*your* machine; in a container that needs `-v ~/Downloads/saveme:/downloads`,
`--user $(id -u):$(id -g)` to avoid root-owned files, and
`-p 127.0.0.1:8765:8765` to keep the loopback binding — three ways to get
permission problems in exchange for one benefit (preinstalled ffmpeg). `uv sync`
already gives you a reproducible environment.

If you want one anyway:

```dockerfile
FROM python:3.11-slim
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/*
COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
COPY src/ ./src/
COPY README.md ./
RUN uv sync --frozen --no-dev
ENV SAVEME_HOST=0.0.0.0 SAVEME_DOWNLOAD_DIR=/downloads SAVEME_DOWNLOAD_ROOT=/downloads
EXPOSE 8765
CMD ["uv", "run", "saveme"]
```

`SAVEME_HOST=0.0.0.0` inside the container is only safe because you publish the
port to `127.0.0.1` on the host. Publishing it to `0.0.0.0` exposes an
unauthenticated service that writes files.
