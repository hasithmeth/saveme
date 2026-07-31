# Third-party licences

saveme itself is **MIT** (see `LICENSE`). The desktop downloads bundle several
other projects; this is what they are and what they're under.

Every archive ships a `licences/` directory containing the full text of each,
plus a written source offer for ffmpeg.

## Bundled in the desktop builds

| Component | Licence | Notes |
|---|---|---|
| **ffmpeg / ffprobe** | **GPL-3.0-or-later** | Built with `--enable-gpl --enable-version3`. Separate programs; saveme runs them as subprocesses. |
| **yt-dlp** | Unlicense (public domain) | |
| **CPython** 3.11 | PSF-2.0 | |
| FastAPI, Starlette, uvicorn, h11 | MIT / BSD-3-Clause | |
| pydantic, pydantic-core | MIT | |
| certifi | MPL-2.0 | Mozilla's CA bundle |
| httptools, websockets, uvloop | MIT / BSD-3-Clause | uvloop is absent on Windows |

## Why bundling GPL ffmpeg does not make saveme GPL

saveme does not link against ffmpeg — not statically, not dynamically, not via
a plugin interface. It hands yt-dlp a filesystem path (`ytdl.py` sets
`ffmpeg_location`), and yt-dlp launches ffmpeg as a separate process that
communicates over a pipe. The GPL treats that as *mere aggregation*: two
independent programs shipped on the same medium, each under its own terms.

What the GPL does require is that the redistributed **ffmpeg binaries** come
with their licence and an offer of corresponding source. Both are in
`licences/` inside every archive, and in `packaging/licenses/` in the
repository.

If you build saveme from source with `uv sync`, no ffmpeg is bundled at all —
you supply your own, and none of this applies.

## Swapping in an LGPL ffmpeg

If GPL is inconvenient for your use, LGPL static builds exist for Windows and
Linux at <https://github.com/BtbN/FFmpeg-Builds>. They omit only GPL-only
*encoders* (libx264, libx265), which saveme never uses — it remuxes video with
`-c copy` and encodes audio with libmp3lame and ffmpeg's native AAC. Point
`packaging/ffmpeg.lock.json` at those assets and re-pin the digests with:

```sh
python packaging/fetch_ffmpeg.py --target <target> --refresh
```

No LGPL static macOS build is published anywhere reliable, which is why the
default is GPL across all four platforms rather than a per-platform mix.

## Your own downloads

None of this affects the videos you download. That is between you, the site,
and its terms of service — saveme neither inspects nor filters what you ask for,
and the responsibility for it is yours. See the
[Disclaimer](README.md#disclaimer) in the README.
