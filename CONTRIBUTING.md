# Contributing

Thanks for looking. This is a small project with a deliberately narrow scope, so
the most useful thing before writing code is a quick issue describing what you
want to change.

## Before you file a bug

**If a particular site fails to extract, it is almost certainly not saveme.**
Site support, format detection and every byte of the download belong to
[yt-dlp](https://github.com/yt-dlp/yt-dlp). Try this first:

```sh
uv lock --upgrade-package yt-dlp && uv sync
```

If a newer yt-dlp fixes it, there is nothing to report here — a packaged build
just pins an older version, and a fresh release is built monthly. If a newer
yt-dlp does *not* fix it, the bug belongs on
[yt-dlp's tracker](https://github.com/yt-dlp/yt-dlp/issues), because that is where
the fix has to happen.

Bugs that do belong here: the UI, the job queue, filenames and paths, the
settings and their precedence, the API, packaging, and auto shutdown.

## Getting set up

```sh
git clone https://github.com/hasithmeth/saveme.git
cd saveme
uv sync --dev
uv run saveme
```

You also want ffmpeg on your PATH — without it, downloads are capped at
pre-merged formats and the audio presets do not run at all.

## Checks

Everything below must pass before a pull request is ready. CI runs the same
three on Linux, macOS and Windows.

```sh
uv run ruff check .
uv run pytest              # offline; the default suite
```

Two suites are deselected by default and are worth running when relevant:

```sh
uv run pytest -m network   # hits the real internet — run after a yt-dlp bump
uv sync --group ui && uv run playwright install chromium
uv run pytest -m ui        # drives a real browser; still offline
```

## House style

- **Ruff is the formatter and the linter.** 100-column lines. Nothing to argue
  about.
- **Comments explain why, not what.** The existing code has a lot of them and
  they nearly all justify a decision that looks odd until you know the reason —
  a lenient format selector, a `ditto` instead of `zip`, a managed Python inside
  manylinux. Match that. A comment restating the line above it is noise.
- **Tests are offline by default.** Anything that needs the network goes behind
  the `network` marker, anything that needs a browser behind `ui`. The default
  suite must stay fast and hermetic.
- **No new runtime dependencies without a reason in the PR description.** Every
  one of them ships inside a 300 MB desktop archive.
- **Scope.** saveme is a local page in front of yt-dlp. Features that turn it
  into a media library, a server product, or an account system are out of scope
  even if they are good ideas.

## Pull requests

Keep them focused — one change per PR. Describe what breaks if the change is
wrong, and say which checks you ran. If your change touches packaging, say which
platform you built and tested on, because packaging bugs are almost never
visible in CI.

By contributing you agree that your work is licensed under the project's
[MIT licence](LICENSE).
