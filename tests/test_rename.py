from __future__ import annotations

import threading
from pathlib import Path

import pytest
from httpx import AsyncClient

from saveme.config import Settings
from saveme.formats import FormatPreset
from saveme.jobs import Job, JobManager, JobStatus
from saveme.models import DownloadItem
from test_jobs import make_manager, wait_for


def enqueue_one(client: AsyncClient):
    return client.post("/api/download", json={"items": [{"url": "https://example.com/a"}]})


def app_of(client: AsyncClient):
    return client._transport.app  # type: ignore[attr-defined]


# -- while the job is still running ---------------------------------------


async def test_rename_before_completion_only_records_the_wish(client: AsyncClient) -> None:
    """There is no stable file to move yet: the download is still writing
    per-stream .part files and output_path is None."""
    started = threading.Event()
    release = threading.Event()
    manager = app_of(client).state.jobs

    def blocking(job, mgr):
        started.set()
        release.wait(5)
        mgr.finish(job.id, JobStatus.COMPLETED)

    manager._runner = blocking
    job_id = (await enqueue_one(client)).json()["jobs"][0]["id"]
    assert started.wait(2)

    try:
        response = await client.post(f"/api/jobs/{job_id}/rename", json={"filename": "My Clip"})
        assert response.status_code == 200
        body = response.json()
        assert body["desired_filename"] == "My Clip"
        assert body["output_path"] is None
    finally:
        release.set()


async def test_rename_bumps_the_version(client: AsyncClient) -> None:
    """Without a bump the UI's since_version poll never re-fetches the job, so
    the new name would never reach the screen."""
    started = threading.Event()
    release = threading.Event()
    manager = app_of(client).state.jobs

    def blocking(job, mgr):
        started.set()
        release.wait(5)
        mgr.finish(job.id, JobStatus.COMPLETED)

    manager._runner = blocking
    job_id = (await enqueue_one(client)).json()["jobs"][0]["id"]
    assert started.wait(2)

    try:
        before = (await client.get("/api/jobs")).json()["max_version"]
        await client.post(f"/api/jobs/{job_id}/rename", json={"filename": "Renamed"})
        after = (await client.get("/api/jobs", params={"since_version": before})).json()
        assert after["max_version"] > before
        assert [j["id"] for j in after["jobs"]] == [job_id]
    finally:
        release.set()


@pytest.mark.parametrize("bad", ["../escape", "", "with/slash", "CON", "trailing."])
async def test_bad_names_are_rejected_up_front(client: AsyncClient, bad: str) -> None:
    """Rejected while the user is looking at the box, not silently dropped at
    completion."""
    started = threading.Event()
    release = threading.Event()
    manager = app_of(client).state.jobs

    def blocking(job, mgr):
        started.set()
        release.wait(5)
        mgr.finish(job.id, JobStatus.COMPLETED)

    manager._runner = blocking
    job_id = (await enqueue_one(client)).json()["jobs"][0]["id"]
    assert started.wait(2)

    try:
        response = await client.post(f"/api/jobs/{job_id}/rename", json={"filename": bad})
        assert response.status_code == 422
        assert response.json()["code"] == "invalid_filename"
    finally:
        release.set()


# -- once the job has completed -------------------------------------------


@pytest.fixture
def completed_job(client: AsyncClient, settings: Settings):
    """A completed job whose output_path points at a real file on disk."""

    async def make(name: str = "original.mp4", subdir: str = "") -> tuple[str, Path]:
        manager = app_of(client).state.jobs
        directory = settings.download_dir / subdir if subdir else settings.download_dir
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / name
        path.write_bytes(b"video data")

        def runner(job, mgr):
            mgr.finish(job.id, JobStatus.COMPLETED, output_path=str(path))

        manager._runner = runner
        job_id = (await enqueue_one(client)).json()["jobs"][0]["id"]
        assert wait_for(lambda: manager.snapshot(job_id).status == "completed")
        return job_id, path

    return make


async def test_completed_job_is_renamed_on_disk(client: AsyncClient, completed_job) -> None:
    job_id, path = await completed_job()

    response = await client.post(f"/api/jobs/{job_id}/rename", json={"filename": "Better Name"})
    assert response.status_code == 200

    body = response.json()
    assert body["filename"] == "Better Name.mp4"
    assert Path(body["output_path"]).name == "Better Name.mp4"
    assert not path.exists()
    assert (path.parent / "Better Name.mp4").read_bytes() == b"video data"


async def test_extension_is_kept_from_the_file(client: AsyncClient, completed_job) -> None:
    """A rename must not be able to turn an .mp4 into an .exe."""
    job_id, path = await completed_job("clip.mp4")
    response = await client.post(f"/api/jobs/{job_id}/rename", json={"filename": "payload.exe"})
    assert response.status_code == 200
    assert response.json()["filename"] == "payload.exe.mp4"


async def test_rename_stays_in_the_playlist_subfolder(
    client: AsyncClient, completed_job
) -> None:
    job_id, path = await completed_job("001 - Track.mp4", subdir="Some Playlist")
    response = await client.post(f"/api/jobs/{job_id}/rename", json={"filename": "Renamed"})
    assert response.status_code == 200
    new = Path(response.json()["output_path"])
    assert new.parent.name == "Some Playlist"
    assert new.is_file()


async def test_collision_is_refused(client: AsyncClient, completed_job) -> None:
    """Consistent with yt-dlp's own overwrites=False."""
    job_id, path = await completed_job("original.mp4")
    (path.parent / "Taken.mp4").write_bytes(b"someone else")

    response = await client.post(f"/api/jobs/{job_id}/rename", json={"filename": "Taken"})
    assert response.status_code == 409
    assert response.json()["code"] == "job_conflict"
    assert path.exists(), "the original must be left alone"
    assert (path.parent / "Taken.mp4").read_bytes() == b"someone else"


async def test_traversal_cannot_escape_the_download_dir(
    client: AsyncClient, completed_job
) -> None:
    job_id, path = await completed_job()
    response = await client.post(f"/api/jobs/{job_id}/rename", json={"filename": "../../escaped"})
    assert response.status_code == 422
    assert path.exists()


async def test_missing_file_reports_a_conflict(client: AsyncClient, completed_job) -> None:
    job_id, path = await completed_job()
    path.unlink()
    response = await client.post(f"/api/jobs/{job_id}/rename", json={"filename": "Whatever"})
    assert response.status_code == 409


# -- terminal states with nothing to rename -------------------------------


@pytest.mark.parametrize(
    ("status", "expected"), [(JobStatus.FAILED, "failed"), (JobStatus.CANCELLED, "cancelled")]
)
async def test_failed_and_cancelled_are_refused(
    client: AsyncClient, status: JobStatus, expected: str
) -> None:
    manager = app_of(client).state.jobs
    manager._runner = lambda job, mgr: mgr.finish(job.id, status, error="nope")
    job_id = (await enqueue_one(client)).json()["jobs"][0]["id"]
    assert wait_for(lambda: manager.snapshot(job_id).status == expected)

    response = await client.post(f"/api/jobs/{job_id}/rename", json={"filename": "Nope"})
    assert response.status_code == 409
    assert expected in response.json()["message"]


async def test_unknown_job_is_404(client: AsyncClient) -> None:
    response = await client.post("/api/jobs/nosuchjob/rename", json={"filename": "x"})
    assert response.status_code == 404


# -- the deferred application at completion --------------------------------


def test_downloader_applies_the_desired_name(settings: Settings, tmp_path: Path) -> None:
    from saveme.downloader import DownloadRunner

    settings.download_dir.mkdir(parents=True, exist_ok=True)
    produced = settings.download_dir / "yt-dlp chose this [abc].mp4"
    produced.write_bytes(b"data")

    job = Job(id="j1", url="https://example.com/v", preset=FormatPreset.BEST)
    job.desired_filename = "What I Wanted"

    runner = DownloadRunner(settings)
    result = runner._apply_desired_name(job, produced, settings.download_dir)

    assert result is not None
    assert Path(result).name == "What I Wanted.mp4"
    assert not produced.exists()


def test_deferred_rename_never_fails_the_download(settings: Settings) -> None:
    """The file is on disk and the download succeeded. Losing the requested
    name is a far better outcome than reporting a failure."""
    from saveme.downloader import DownloadRunner

    settings.download_dir.mkdir(parents=True, exist_ok=True)
    produced = settings.download_dir / "clip.mp4"
    produced.write_bytes(b"data")
    (settings.download_dir / "Taken.mp4").write_bytes(b"other")

    runner = DownloadRunner(settings)

    job = Job(id="j1", url="https://example.com/v", preset=FormatPreset.BEST)
    job.desired_filename = "Taken"  # collides
    assert runner._apply_desired_name(job, produced, settings.download_dir) is None

    job.desired_filename = "../escape"  # invalid
    assert runner._apply_desired_name(job, produced, settings.download_dir) is None

    assert produced.exists(), "the download must survive a rejected rename"


def test_rename_does_not_break_partial_cleanup(settings: Settings) -> None:
    """_cleanup_partials globs on job.filename. If a rename overwrote it, a
    later cancel would look for the wrong stem and leak .part files."""
    from saveme.downloader import DownloadRunner

    settings.download_dir.mkdir(parents=True, exist_ok=True)
    partial = settings.download_dir / "yt-dlp-name.mp4.part"
    partial.write_bytes(b"x")

    job = Job(id="j1", url="https://example.com/v", preset=FormatPreset.BEST)
    job.filename = "yt-dlp-name.mp4"
    job.desired_filename = "Totally Different"

    DownloadRunner(settings)._cleanup_partials(job)
    assert not partial.exists(), "cleanup must still key off the yt-dlp name"


def test_manager_rename_works_on_a_terminal_job(settings: Settings) -> None:
    """update() silently no-ops on terminal jobs, which is exactly the case a
    completed-job rename needs — hence a dedicated method."""
    manager: JobManager = make_manager(
        settings, lambda job, mgr: mgr.finish(job.id, JobStatus.COMPLETED)
    )
    views, _ = manager.enqueue(
        [DownloadItem(url="https://example.com/v")], preset=FormatPreset.BEST
    )
    job_id = views[0].id
    assert wait_for(lambda: manager.snapshot(job_id).status == "completed")

    before = manager.snapshot(job_id).version
    view = manager.rename(job_id, desired_filename="New", filename="New.mp4")

    assert view.desired_filename == "New"
    assert view.filename == "New.mp4"
    assert view.version > before
    assert view.status == "completed", "renaming must not disturb the status"
