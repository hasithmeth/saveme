"""Settings, the runtime overlay, and download-directory validation."""

from __future__ import annotations

import contextlib
import json
import logging
import os
import sys
import uuid
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from .errors import ConfigError
from .formats import FormatPreset
from .resources import env_files, is_frozen

log = logging.getLogger(__name__)

# Only these may be changed from the UI. `max_concurrent_downloads` is
# deliberately excluded: changing it requires replacing the download executor,
# so it stays environment-only.
RUNTIME_EDITABLE: tuple[str, ...] = ("download_dir", "default_preset")

SourceName = Literal["runtime", "env", "default"]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="SAVEME_",
        # A plain ".env" resolves against the working directory, which for a
        # double-clicked app is "/" on macOS and C:\Windows\System32 on
        # Windows — so a .env sitting beside the executable would never be
        # read. env_files() adds that location, keeping CWD highest priority.
        env_file=env_files(),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # server
    host: str = "127.0.0.1"
    port: int = Field(default=8765, ge=1, le=65535)

    # storage
    download_dir: Path = Path("~/Downloads/saveme")
    download_root: Path = Path("~")

    # behaviour
    max_concurrent_downloads: int = Field(default=2, ge=1, le=8)
    default_preset: FormatPreset = FormatPreset.BEST
    playlist_entry_limit: int = Field(default=500, ge=1, le=5000)
    job_retention_hours: float = Field(default=24.0, gt=0)
    concurrent_fragment_downloads: int = Field(default=1, ge=1, le=16)

    # auth / networking
    cookies_file: Path | None = None
    cookies_from_browser: str | None = None
    allowed_url_schemes: frozenset[str] = frozenset({"http", "https"})
    # Extra Host header values to accept, for reaching saveme from a phone on
    # the same network. The allowlist exists to stop DNS rebinding, so this is
    # opt-in and deliberately never wildcards.
    extra_allowed_hosts: frozenset[str] = frozenset()
    ffmpeg_location: Path | None = None
    # Browser impersonation. "auto" picks any target the backend supports,
    # "off" disables it, anything else is a yt-dlp target ("chrome",
    # "chrome:windows-10"). On by default: a growing number of sites reject
    # yt-dlp's default TLS fingerprint outright.
    impersonate: str = "auto"

    # lifecycle
    # A frozen build has no console to Ctrl-C (packaging/saveme.spec sets
    # console=not IS_WIN), so a process left behind after the tab closes can
    # only be stopped from Task Manager. Tie the lifetime to the UI there.
    # Off otherwise: `saveme` run from a terminal is often deliberately kept
    # alive as a local service, with no browser attached for long stretches.
    exit_when_idle: bool = Field(default_factory=is_frozen)
    # Long enough to ride out a reload or an in-page navigation, short enough
    # that closing the window feels like quitting.
    idle_exit_grace_seconds: float = Field(default=15.0, gt=0)

    # runtime config
    allow_runtime_config: bool = True
    runtime_config_path: Path = Path("~/.config/saveme/runtime.json")

    log_level: str = "INFO"

    @field_validator(
        "download_dir",
        "download_root",
        "cookies_file",
        "ffmpeg_location",
        "runtime_config_path",
        mode="after",
    )
    @classmethod
    def _expand(cls, value: Path | None) -> Path | None:
        if value is None:
            return None
        return value.expanduser().resolve()

    @property
    def is_loopback(self) -> bool:
        return self.host in {"127.0.0.1", "::1", "localhost"}


# --------------------------------------------------------------------------
# Path validation
# --------------------------------------------------------------------------

_PROBE_PREFIX = ".saveme-write-test-"


def _nearest_existing_ancestor(path: Path) -> Path:
    for candidate in [path, *path.parents]:
        if candidate.exists():
            return candidate
    return Path(path.anchor or os.sep)


def _write_probe(directory: Path) -> None:
    """Actually write a file.

    `os.access(W_OK)` misses read-only mounts, full disks, and SELinux/AppArmor
    denials — and on Windows it reflects only the read-only *attribute* and
    ignores ACLs entirely, so it is close to meaningless there.
    """
    probe = directory / f"{_PROBE_PREFIX}{uuid.uuid4().hex}"
    try:
        probe.write_bytes(b"")
    except OSError as exc:
        raise ConfigError(
            f"Cannot write to {directory}: {exc.strerror or exc}",
            code="not_writable",
            status_code=422,
        ) from exc
    finally:
        with contextlib.suppress(OSError):  # best effort cleanup
            probe.unlink()


def validate_download_dir(raw: str | Path, *, root: Path, create: bool = True) -> Path:
    """Validate (and optionally create) a download directory.

    Used identically at startup and from `PUT /api/config`, so a path that the
    server accepted at boot cannot be rejected later or vice versa.
    """
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        raise ConfigError("Download directory cannot be empty.", code="empty_path")

    candidate = Path(str(raw).strip()).expanduser()

    if not candidate.is_absolute():
        raise ConfigError(
            "Download directory must be an absolute path (or start with ~).",
            code="not_absolute",
        )

    resolved = candidate.resolve()
    root_resolved = root.expanduser().resolve()

    if not resolved.is_relative_to(root_resolved):
        hint = (
            "On Windows each drive is a separate root, so saving to another "
            "drive requires setting SAVEME_DOWNLOAD_ROOT to that drive."
            if sys.platform == "win32"
            else "Set SAVEME_DOWNLOAD_ROOT to widen the allowed area."
        )
        raise ConfigError(
            f"{resolved} is outside the allowed root {root_resolved}. {hint}",
            code="outside_root",
            status_code=403,
        )

    if resolved.exists():
        if not resolved.is_dir():
            raise ConfigError(f"{resolved} exists but is not a directory.", code="not_a_directory")
        if create:
            _write_probe(resolved)
        return resolved

    # Check the nearest existing ancestor *before* creating anything, so a bad
    # path produces a clean error instead of a half-created directory tree.
    ancestor = _nearest_existing_ancestor(resolved)
    if not ancestor.is_dir():
        raise ConfigError(
            f"Cannot create {resolved}: {ancestor} is not a directory.",
            code="bad_ancestor",
        )
    if not create:
        return resolved

    _write_probe(ancestor)
    try:
        resolved.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise ConfigError(
            f"Cannot create {resolved}: {exc.strerror or exc}", code="not_writable"
        ) from exc
    _write_probe(resolved)
    return resolved


def describe_path(raw: str, *, root: Path) -> dict[str, Any]:
    """Non-destructive check used by the settings UI for live feedback."""
    try:
        expanded = Path(str(raw).strip()).expanduser()
        resolved = validate_download_dir(raw, root=root, create=False)
    except ConfigError as exc:
        return {
            "valid": False,
            "resolved": None,
            "exists": False,
            "will_create": False,
            "error": exc.message,
            "code": exc.code,
        }
    exists = resolved.exists()
    return {
        "valid": True,
        "resolved": str(resolved),
        "exists": exists,
        "will_create": not exists,
        "error": None,
        "code": None,
        "expanded_from": str(expanded) if str(expanded) != str(resolved) else None,
    }


# --------------------------------------------------------------------------
# Runtime overlay
# --------------------------------------------------------------------------


def load_overlay(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, json.JSONDecodeError) as exc:
        log.warning("ignoring unreadable runtime config at %s: %s", path, exc)
        return {}
    if not isinstance(data, dict):
        log.warning("ignoring runtime config at %s: expected a JSON object", path)
        return {}
    return {k: v for k, v in data.items() if k in RUNTIME_EDITABLE}


def save_overlay(path: Path, values: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {k: str(v) if isinstance(v, Path) else v for k, v in values.items()}
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")
    os.replace(tmp, path)


class ConfigState:
    """The effective settings plus where each runtime-editable value came from.

    Precedence, highest first: runtime overlay -> environment/.env -> defaults.
    The overlay wins because it is the most recent explicit user action; if the
    environment won, clicking Save in the UI would silently do nothing for
    anyone who had set SAVEME_DOWNLOAD_DIR.
    """

    def __init__(
        self,
        settings: Settings,
        sources: dict[str, SourceName],
        baseline: Settings | None = None,
        env_fields: set[str] | None = None,
    ) -> None:
        self.settings = settings
        self.sources = sources
        # The settings as they were *before* the overlay was applied. "Reset to
        # environment default" restores from here — not from the class defaults,
        # which may point outside the configured download root entirely.
        #
        # Always a copy: PUT /api/config mutates `settings` in place, and a
        # baseline aliasing that same object would track the change and make
        # reset a silent no-op.
        self.baseline = (baseline if baseline is not None else settings).model_copy(deep=True)
        self.env_fields = env_fields or set()

    def source_of(self, field: str) -> SourceName:
        return self.sources.get(field, "default")

    def baseline_source(self, field: str) -> SourceName:
        return "env" if field in self.env_fields else "default"


def build_config(**overrides: Any) -> ConfigState:
    base = Settings(**overrides)
    env_fields = set(base.model_fields_set)

    overlay: dict[str, Any] = {}
    if base.allow_runtime_config:
        overlay = load_overlay(base.runtime_config_path)
        # An explicit override (a CLI flag) beats the stored overlay.
        overlay = {k: v for k, v in overlay.items() if k not in overrides}

    if overlay:
        try:
            settings = Settings(**overrides, **overlay)
        except Exception as exc:  # noqa: BLE001 - a corrupt overlay must not brick startup
            log.warning("ignoring invalid runtime config: %s", exc)
            settings, overlay = base, {}
    else:
        settings = base

    sources: dict[str, SourceName] = {}
    for field in RUNTIME_EDITABLE:
        if field in overlay:
            sources[field] = "runtime"
        elif field in overrides or field in env_fields:
            sources[field] = "env"
        else:
            sources[field] = "default"
    env_fields = env_fields | set(overrides)
    return ConfigState(settings, sources, baseline=base, env_fields=env_fields)


@lru_cache(maxsize=1)
def get_config() -> ConfigState:
    return build_config()


def get_settings() -> Settings:
    return get_config().settings
