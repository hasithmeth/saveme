# Security policy

## Supported versions

Only the latest release is supported. saveme has no update channel and no
back-porting: fixes go into the next release, which is built monthly or on
demand.

## Reporting a vulnerability

**Do not open a public issue for a security problem.** Use GitHub's private
reporting instead — *Security → Report a vulnerability* on
<https://github.com/hasithmeth/saveme/security/advisories/new> — or email
<hasithmethmal@gmail.com>.

Please include what you did, what happened, and what you expected. A proof of
concept helps enormously. This is a small project maintained in spare time;
expect an acknowledgement within a week or so, not within hours.

## Threat model

saveme is a local web service with **no authentication**. Anything that can
reach its port can queue downloads and write files. That is by design — it binds
`127.0.0.1` and is meant for the machine it runs on. The defences that exist are
there to stop *remote* code from driving your local instance:

- **Origin checks** reject cross-origin state-changing requests, so a website
  you happen to be visiting cannot make your instance download things.
- **A `Host` header allowlist** blocks DNS rebinding, which an Origin check alone
  does not stop. `SAVEME_EXTRA_ALLOWED_HOSTS` widens it one exact hostname at a
  time — never a wildcard.
- **A download-directory jail** (`SAVEME_DOWNLOAD_ROOT`) means the API cannot be
  talked into writing to `~/.ssh` or an autostart directory.
- **Path containment** is verified before a job reports success, because
  downloaded filenames come from remote metadata. Names typed into Rename go
  through the same check plus a sanitiser.

### In scope

Anything that defeats one of the above: an Origin or Host bypass, a path
traversal that escapes the download root, a way for a remote page to enqueue a
job, argument injection into yt-dlp or ffmpeg, or a way to read files outside the
download directory through the API.

### Out of scope

- **The absence of authentication.** It is documented, deliberate, and not a
  vulnerability on its own.
- **Consequences of deliberately widening the defaults** — binding `0.0.0.0` and
  allowlisting the host, or setting `SAVEME_DOWNLOAD_ROOT=/`. Both are documented
  as trade-offs you are opting into.
- **Anything inside yt-dlp or ffmpeg.** Report those to
  [yt-dlp](https://github.com/yt-dlp/yt-dlp/security) or
  [FFmpeg](https://ffmpeg.org/security.html) — a saveme issue cannot fix them,
  and a saveme release only re-pins the version.
- **Unsigned binaries triggering SmartScreen or Gatekeeper.** Known, documented,
  and a matter of paid certificates rather than a defect.
