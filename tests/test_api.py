from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from httpx import AsyncClient

from saveme.config import ConfigState
from saveme.extractor import Extractor


class StubExtractor(Extractor):
    """Substituted through app.state so no test touches the network."""

    def __init__(self, settings, raw: dict[str, Any] | None = None) -> None:
        super().__init__(settings, None)
        self.raw = raw or {}
        self.error: Exception | None = None
        self.calls: list[str] = []

    def extract_sync(self, url: str, *, flat: bool = True, force_playlist: bool = False) -> dict:
        self.calls.append(url)
        if self.error is not None:
            raise self.error
        return self.raw


def install_extractor(client: AsyncClient, raw: dict, error: Exception | None = None):
    app = client._transport.app  # type: ignore[attr-defined]
    stub = StubExtractor(app.state.config.settings, raw)
    stub.error = error
    app.state.extractor = stub
    return stub


def app_of(client: AsyncClient):
    return client._transport.app  # type: ignore[attr-defined]


# -- health ----------------------------------------------------------------


async def test_health_ok_with_ffmpeg(client: AsyncClient) -> None:
    response = await client.get("/api/health")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["ffmpeg"]["available"] is True
    assert body["download_dir_writable"] is True
    assert body["ytdlp_version"]


async def test_health_degraded_without_ffmpeg(client_no_ffmpeg: AsyncClient) -> None:
    body = (await client_no_ffmpeg.get("/api/health")).json()
    assert body["status"] == "degraded"
    assert body["ffmpeg"]["available"] is False
    assert body["ffmpeg"]["install_hint"]


# -- extraction ------------------------------------------------------------


async def test_extract_single_video(client: AsyncClient, single_video_info: dict) -> None:
    install_extractor(client, single_video_info)
    response = await client.post("/api/extract", json={"url": "https://example.com/v"})
    assert response.status_code == 200
    body = response.json()
    assert body["kind"] == "video"
    assert body["playlist"] is None
    assert body["video"]["uploader"] == "Blender Foundation"


async def test_extract_playlist(client: AsyncClient, playlist_flat_info: dict) -> None:
    install_extractor(client, playlist_flat_info)
    body = (await client.post("/api/extract", json={"url": "https://example.com/p"})).json()
    assert body["kind"] == "playlist"
    assert body["video"] is None
    assert len(body["playlist"]["entries"]) == 3


@pytest.mark.parametrize("url", ["file:///etc/passwd", "ftp://example.com/x", "notaurl"])
async def test_extract_rejects_bad_schemes(client: AsyncClient, url: str) -> None:
    response = await client.post("/api/extract", json={"url": url})
    assert response.status_code == 400
    assert response.json()["code"] == "invalid_url"


async def test_extract_maps_unsupported_url(client: AsyncClient) -> None:
    from yt_dlp.utils import DownloadError, UnsupportedError

    inner = UnsupportedError("https://example.com/nope")
    wrapped = DownloadError("ERROR: Unsupported URL", (type(inner), inner, None))
    install_extractor(client, {}, error=wrapped)
    response = await client.post("/api/extract", json={"url": "https://example.com/nope"})
    assert response.status_code == 400
    assert response.json()["code"] == "unsupported_url"


async def test_extracted_titles_are_returned_verbatim(client: AsyncClient) -> None:
    """Escaping is the UI's job (it uses textContent). The API must not mangle
    titles, and the frontend must never put them through innerHTML."""
    payload = "<img src=x onerror=alert(1)>"
    install_extractor(client, {"id": "x", "title": payload})
    body = (await client.post("/api/extract", json={"url": "https://example.com/x"})).json()
    assert body["video"]["title"] == payload


# -- downloads -------------------------------------------------------------


def stub_jobs(client: AsyncClient) -> None:
    """Swap in a runner that completes instantly, so API tests never download."""
    from saveme.jobs import JobStatus

    manager = app_of(client).state.jobs
    manager._runner = lambda job, mgr: mgr.finish(job.id, JobStatus.COMPLETED)


async def test_enqueue_returns_202_and_jobs(client: AsyncClient) -> None:
    stub_jobs(client)
    response = await client.post(
        "/api/download",
        json={"items": [{"url": "https://example.com/a"}, {"url": "https://example.com/b"}],
              "preset": "720p"},
    )
    assert response.status_code == 202
    body = response.json()
    assert len(body["jobs"]) == 2
    assert body["batch_id"]
    assert all(j["batch_id"] == body["batch_id"] for j in body["jobs"])


async def test_single_download_has_no_batch_id(client: AsyncClient) -> None:
    stub_jobs(client)
    body = (
        await client.post("/api/download", json={"items": [{"url": "https://example.com/a"}]})
    ).json()
    assert body["batch_id"] is None


async def test_enqueue_rejects_bad_url(client: AsyncClient) -> None:
    response = await client.post("/api/download", json={"items": [{"url": "file:///etc/shadow"}]})
    assert response.status_code == 400
    assert response.json()["code"] == "invalid_url"


async def test_enqueue_rejects_empty_list(client: AsyncClient) -> None:
    assert (await client.post("/api/download", json={"items": []})).status_code == 422


@pytest.mark.parametrize("preset", ["audio-mp3", "audio-m4a"])
async def test_audio_preset_requires_ffmpeg(client_no_ffmpeg: AsyncClient, preset: str) -> None:
    response = await client_no_ffmpeg.post(
        "/api/download", json={"items": [{"url": "https://example.com/a"}], "preset": preset}
    )
    assert response.status_code == 400
    assert response.json()["code"] == "ffmpeg_required"


async def test_video_preset_allowed_without_ffmpeg(client_no_ffmpeg: AsyncClient) -> None:
    stub_jobs(client_no_ffmpeg)
    response = await client_no_ffmpeg.post(
        "/api/download", json={"items": [{"url": "https://example.com/a"}], "preset": "best"}
    )
    assert response.status_code == 202
    assert any("ffmpeg" in w for w in response.json()["jobs"][0]["warnings"])


# -- job listing -----------------------------------------------------------


async def test_since_version_delta(client: AsyncClient) -> None:
    stub_jobs(client)
    await client.post("/api/download", json={"items": [{"url": "https://example.com/a"}]})
    first = (await client.get("/api/jobs")).json()
    cursor = first["max_version"]

    unchanged = (await client.get("/api/jobs", params={"since_version": cursor})).json()
    assert unchanged["jobs"] == []

    await client.post("/api/download", json={"items": [{"url": "https://example.com/b"}]})
    delta = (await client.get("/api/jobs", params={"since_version": cursor})).json()
    assert len(delta["jobs"]) == 1
    assert delta["max_version"] > cursor


async def test_status_filter(client: AsyncClient) -> None:
    stub_jobs(client)
    await client.post("/api/download", json={"items": [{"url": "https://example.com/a"}]})
    body = (await client.get("/api/jobs", params={"status": "completed"})).json()
    assert body["total_count"] == 1
    assert all(j["status"] == "completed" for j in body["jobs"])
    empty = (await client.get("/api/jobs", params={"status": "downloading"})).json()
    assert empty["jobs"] == []


async def test_get_and_delete_job(client: AsyncClient) -> None:
    stub_jobs(client)
    job = (
        await client.post("/api/download", json={"items": [{"url": "https://example.com/a"}]})
    ).json()["jobs"][0]

    detail = await client.get(f"/api/jobs/{job['id']}")
    assert detail.status_code == 200

    assert (await client.delete(f"/api/jobs/{job['id']}")).status_code == 204
    assert (await client.get(f"/api/jobs/{job['id']}")).status_code == 404


async def test_unknown_job_is_404(client: AsyncClient) -> None:
    response = await client.get("/api/jobs/doesnotexist")
    assert response.status_code == 404
    assert response.json()["code"] == "job_not_found"


async def test_cancel_terminal_job_is_409(client: AsyncClient) -> None:
    stub_jobs(client)
    job = (
        await client.post("/api/download", json={"items": [{"url": "https://example.com/a"}]})
    ).json()["jobs"][0]
    response = await client.post(f"/api/jobs/{job['id']}/cancel")
    assert response.status_code == 409
    assert response.json()["code"] == "job_conflict"


async def test_clear_completed(client: AsyncClient) -> None:
    stub_jobs(client)
    await client.post("/api/download", json={"items": [{"url": "https://example.com/a"}]})
    body = (await client.post("/api/jobs/clear-completed")).json()
    assert body["removed"] == 1
    assert (await client.get("/api/jobs")).json()["jobs"] == []


# -- config ----------------------------------------------------------------


async def test_get_config_reports_sources(client: AsyncClient) -> None:
    body = (await client.get("/api/config")).json()
    assert body["download_dir"]["source"] == "env"
    assert body["max_concurrent_downloads"]["editable"] is False
    assert {p["value"] for p in body["presets"]} == {
        "best",
        "1080p",
        "720p",
        "audio-mp3",
        "audio-m4a",
    }
    assert [p for p in body["presets"] if p["value"] == "audio-mp3"][0]["requires_ffmpeg"] is True


async def test_update_download_dir(client: AsyncClient, tmp_path: Path) -> None:
    target = tmp_path / "elsewhere"
    response = await client.put("/api/config", json={"download_dir": str(target)})
    assert response.status_code == 200
    body = response.json()
    assert body["download_dir"]["value"] == str(target.resolve())
    assert body["download_dir"]["source"] == "runtime"
    assert target.is_dir()


async def test_update_download_dir_outside_root_is_403(
    client: AsyncClient, tmp_path: Path
) -> None:
    # Absolute *and* outside the root (which is tmp_path). A POSIX literal like
    # "/etc/saveme" is rootless-but-driveless on Windows, so it fails the
    # is_absolute() check first and comes back 422 instead of reaching the root
    # comparison at all. Anchoring on tmp_path gives a native absolute path on
    # both. Nothing is created: the root check runs before the mkdir.
    outside = Path(tmp_path.anchor) / "saveme-outside-root"
    response = await client.put("/api/config", json={"download_dir": str(outside)})
    assert response.status_code == 403
    assert response.json()["code"] == "outside_root"


async def test_update_download_dir_relative_is_422(client: AsyncClient) -> None:
    response = await client.put("/api/config", json={"download_dir": "relative/dir"})
    assert response.status_code == 422
    assert response.json()["code"] == "not_absolute"


async def test_update_rejected_while_downloads_active(
    client: AsyncClient, tmp_path: Path
) -> None:
    """In-flight jobs already hold the old path; a split outcome is worse than
    a refusal."""
    import threading

    from saveme.jobs import JobStatus

    started = threading.Event()
    release = threading.Event()
    manager = app_of(client).state.jobs

    def blocking(job, mgr):
        started.set()
        release.wait(5)
        mgr.finish(job.id, JobStatus.COMPLETED)

    manager._runner = blocking
    await client.post("/api/download", json={"items": [{"url": "https://example.com/a"}]})
    assert started.wait(2)
    try:
        response = await client.put("/api/config", json={"download_dir": str(tmp_path / "new")})
        assert response.status_code == 409
    finally:
        release.set()


async def test_update_default_preset(client: AsyncClient) -> None:
    body = (await client.put("/api/config", json={"default_preset": "720p"})).json()
    assert body["default_preset"]["value"] == "720p"
    assert body["default_preset"]["source"] == "runtime"


async def test_reset_drops_the_overlay_value(client: AsyncClient) -> None:
    await client.put("/api/config", json={"default_preset": "720p"})
    body = (await client.put("/api/config", json={"reset": ["default_preset"]})).json()
    assert body["default_preset"]["value"] == "best"
    assert body["default_preset"]["source"] == "default"


async def test_reset_restores_the_environment_value_not_the_class_default(
    client: AsyncClient, tmp_path: Path
) -> None:
    """The built-in default is ~/Downloads/saveme, which sits outside a custom
    SAVEME_DOWNLOAD_ROOT -- resetting to it would 403 instead of working."""
    original = (await client.get("/api/config")).json()["download_dir"]["value"]

    await client.put("/api/config", json={"download_dir": str(tmp_path / "moved")})
    assert (await client.get("/api/config")).json()["download_dir"]["source"] == "runtime"

    response = await client.put("/api/config", json={"reset": ["download_dir"]})
    assert response.status_code == 200
    body = response.json()
    assert body["download_dir"]["value"] == original
    assert body["download_dir"]["source"] in {"env", "default"}


async def test_runtime_config_can_be_disabled(config_state: ConfigState, client_factory) -> None:
    config_state.settings.allow_runtime_config = False
    client = await client_factory(config_state)
    response = await client.put("/api/config", json={"default_preset": "720p"})
    assert response.status_code == 403
    assert response.json()["code"] == "runtime_config_disabled"
    assert (await client.get("/api/config")).json()["allow_runtime_config"] is False


async def test_validate_path_endpoint(client: AsyncClient, tmp_path: Path) -> None:
    ok = (
        await client.post("/api/config/validate-path", json={"path": str(tmp_path / "new")})
    ).json()
    assert ok["valid"] is True and ok["will_create"] is True
    assert not (tmp_path / "new").exists(), "validation must not create anything"

    bad = (await client.post("/api/config/validate-path", json={"path": "nope"})).json()
    assert bad["valid"] is False and bad["code"] == "not_absolute"


# -- security --------------------------------------------------------------


async def test_cross_origin_write_is_blocked(client: AsyncClient) -> None:
    response = await client.post(
        "/api/download",
        json={"items": [{"url": "https://example.com/a"}]},
        headers={"Origin": "https://evil.example"},
    )
    assert response.status_code == 403
    assert response.json()["code"] == "forbidden_origin"


async def test_same_origin_write_is_allowed(client: AsyncClient) -> None:
    stub_jobs(client)
    response = await client.post(
        "/api/download",
        json={"items": [{"url": "https://example.com/a"}]},
        headers={"Origin": "http://127.0.0.1:8765"},
    )
    assert response.status_code == 202


async def test_localhost_origin_is_allowed(client: AsyncClient) -> None:
    stub_jobs(client)
    response = await client.post(
        "/api/download",
        json={"items": [{"url": "https://example.com/a"}]},
        headers={"Origin": "http://localhost:8765"},
    )
    assert response.status_code == 202


async def test_missing_origin_is_allowed(client: AsyncClient) -> None:
    """curl and the test suite send no Origin; browsers always do on writes."""
    stub_jobs(client)
    response = await client.post("/api/download", json={"items": [{"url": "https://example.com/a"}]})
    assert response.status_code == 202


async def test_cross_origin_read_is_allowed(client: AsyncClient) -> None:
    response = await client.get("/api/health", headers={"Origin": "https://evil.example"})
    assert response.status_code == 200


async def test_rebound_host_is_blocked(client: AsyncClient) -> None:
    """The Host allowlist is what stops DNS rebinding — a rebound name sends a
    same-origin Origin header, so the Origin check alone would let it through."""
    response = await client.get("/api/health", headers={"Host": "attacker.example"})
    assert response.status_code == 403
    assert response.json()["code"] == "forbidden_host"


async def test_loopback_host_with_port_is_allowed(client: AsyncClient) -> None:
    response = await client.get("/api/health", headers={"Host": "127.0.0.1:8765"})
    assert response.status_code == 200


async def test_error_messages_do_not_leak_home_paths(client: AsyncClient) -> None:
    from yt_dlp.utils import DownloadError

    home = str(Path.home())
    install_extractor(client, {}, error=DownloadError(f"failed reading {home}/cookies.txt"))
    body = (await client.post("/api/extract", json={"url": "https://example.com/x"})).json()
    assert home not in (body.get("detail") or "")
    assert home not in body["message"]


async def test_extra_allowed_hosts_lets_a_lan_client_in(
    config_state: ConfigState, client_factory
) -> None:
    """Reaching saveme from a phone means the Host header is the LAN IP, which
    the anti-rebinding allowlist rejects by default."""
    config_state.settings.extra_allowed_hosts = frozenset({"192.168.1.50"})
    client = await client_factory(config_state)

    allowed = await client.get("/api/health", headers={"Host": "192.168.1.50:8765"})
    assert allowed.status_code == 200

    blocked = await client.get("/api/health", headers={"Host": "192.168.1.99"})
    assert blocked.status_code == 403


async def test_extra_allowed_hosts_also_accepts_that_origin(
    config_state: ConfigState, client_factory
) -> None:
    """The page a phone loads is served from the LAN IP, so its own fetches
    carry that as Origin — allowing the Host without the Origin would block
    every button in the UI."""
    config_state.settings.extra_allowed_hosts = frozenset({"192.168.1.50"})
    client = await client_factory(config_state)

    response = await client.post(
        "/api/download",
        json={"items": [{"url": "https://example.com/a"}]},
        headers={"Host": "192.168.1.50:8765", "Origin": "http://192.168.1.50:8765"},
    )
    assert response.status_code == 202


async def test_default_still_rejects_lan_hosts(client: AsyncClient) -> None:
    """The opt-in must be opt-in: no setting, no LAN access."""
    response = await client.get("/api/health", headers={"Host": "192.168.1.50:8765"})
    assert response.status_code == 403
    assert response.json()["code"] == "forbidden_host"
