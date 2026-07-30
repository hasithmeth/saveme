from __future__ import annotations

import threading
import time
from pathlib import Path

import pytest

from saveme.config import Settings
from saveme.errors import FFmpegRequiredError, JobConflictError, JobNotFoundError
from saveme.formats import FormatPreset
from saveme.jobs import TERMINAL, Job, JobManager, JobStatus
from saveme.models import DownloadItem
from saveme.system import FFmpegInfo


def item(url: str, **kwargs) -> DownloadItem:
    return DownloadItem(url=url, **kwargs)


def make_manager(settings: Settings, runner, ffmpeg: FFmpegInfo | None = None) -> JobManager:
    return JobManager(
        settings=settings,
        ffmpeg=ffmpeg or FFmpegInfo(available=True, path="/usr/bin/ffmpeg", source="path"),
        runner=runner,
    )


def wait_for(predicate, timeout: float = 5.0, interval: float = 0.01) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return False


def replaying_runner(events: list[dict], *, final: JobStatus = JobStatus.COMPLETED, pp=None):
    """Feed scripted hook payloads through the manager, as a worker would."""

    def runner(job: Job, manager: JobManager) -> None:
        from saveme.downloader import DownloadRunner, _Cancelled

        real = DownloadRunner(manager.settings, manager.ffmpeg)
        hook = real._progress_hook(job, manager)
        pp_hook = real._postprocessor_hook(job, manager)
        try:
            for event in events:
                hook(dict(event))
            for event in pp or []:
                pp_hook(dict(event))
        except _Cancelled:
            manager.finish(job.id, JobStatus.CANCELLED, error="Cancelled.")
            return
        manager.finish(job.id, final, error=None if final is JobStatus.COMPLETED else "boom")

    return runner


# -- happy path ------------------------------------------------------------


def test_full_lifecycle(settings: Settings, progress_events: dict) -> None:
    manager = make_manager(
        settings,
        replaying_runner(progress_events["merge_two_streams"], pp=progress_events["postprocess"]),
    )
    views, batch = manager.enqueue([item("https://example.com/v")], preset=FormatPreset.BEST)
    job_id = views[0].id
    assert batch is None
    assert views[0].status == "pending"

    assert wait_for(lambda: manager.snapshot(job_id).status == "completed")
    final = manager.snapshot(job_id)
    assert final.percent == 100.0
    assert final.finished_at is not None
    assert final.speed is None and final.eta is None
    assert final.error is None


def test_percent_from_total_bytes(settings: Settings, progress_events: dict) -> None:
    seen: list[float] = []

    def runner(job: Job, manager: JobManager) -> None:
        from saveme.downloader import DownloadRunner

        hook = DownloadRunner(manager.settings, manager.ffmpeg)._progress_hook(job, manager)
        for event in progress_events["merge_two_streams"][:3]:
            hook(dict(event))
            seen.append(manager.snapshot(job.id).percent)
        manager.finish(job.id, JobStatus.COMPLETED)

    manager = make_manager(settings, runner)
    views, _ = manager.enqueue([item("https://example.com/v")], preset=FormatPreset.BEST)
    assert wait_for(lambda: manager.snapshot(views[0].id).status == "completed")
    assert seen == [0.0, 45.0, 100.0]


def test_percent_from_estimate_is_flagged(settings: Settings, progress_events: dict) -> None:
    manager = make_manager(settings, replaying_runner(progress_events["estimate_only"]))
    views, _ = manager.enqueue([item("https://example.com/v")], preset=FormatPreset.BEST)
    job_id = views[0].id
    assert wait_for(lambda: manager.snapshot(job_id).status == "completed")
    # A jumpy bar is fine as long as the UI can label it as an estimate.
    assert manager.snapshot(job_id).total_is_estimate is True


def test_missing_total_does_not_divide_by_zero(
    settings: Settings, progress_events: dict
) -> None:
    """HLS/DASH often report neither total; percent must stay 0.0, not NaN."""
    percents: list[float] = []

    def runner(job: Job, manager: JobManager) -> None:
        from saveme.downloader import DownloadRunner

        hook = DownloadRunner(manager.settings, manager.ffmpeg)._progress_hook(job, manager)
        for event in progress_events["no_total"]:
            hook(dict(event))
            percents.append(manager.snapshot(job.id).percent)
        manager.finish(job.id, JobStatus.COMPLETED)

    manager = make_manager(settings, runner)
    views, _ = manager.enqueue([item("https://example.com/v")], preset=FormatPreset.BEST)
    assert wait_for(lambda: manager.snapshot(views[0].id).status == "completed")
    assert percents == [0.0]


def test_two_finished_events_do_not_complete_the_job(
    settings: Settings, progress_events: dict
) -> None:
    """`finished` fires once per stream. A merged download fires it twice, and
    treating the first as completion would report success mid-download."""
    statuses: list[str] = []

    def runner(job: Job, manager: JobManager) -> None:
        from saveme.downloader import DownloadRunner

        hook = DownloadRunner(manager.settings, manager.ffmpeg)._progress_hook(job, manager)
        for event in progress_events["merge_two_streams"]:
            hook(dict(event))
            statuses.append(manager.snapshot(job.id).status)
        manager.finish(job.id, JobStatus.COMPLETED)

    manager = make_manager(settings, runner)
    views, _ = manager.enqueue([item("https://example.com/v")], preset=FormatPreset.BEST)
    assert wait_for(lambda: manager.snapshot(views[0].id).status == "completed")
    # 5 downloading + 2 finished events; `finished` must leave the status alone
    # rather than advancing it, so every observation is still "downloading".
    assert len(statuses) == 7
    assert set(statuses) == {"downloading"}
    assert "completed" not in statuses


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (None, None),
        (0, 0),
        (42, 42),
        (992532349.0909091, 992532349),
        (861.3636363636364, 861),
        (0.4, 0),  # rounds to 0, which the caller turns back into None
        ("nonsense", None),
        (float("nan"), None),
        (float("inf"), None),
    ],
)
def test_as_int_coerces_yt_dlp_progress_numbers(value, expected) -> None:
    from saveme.downloader import _as_int

    assert _as_int(value) == expected


def test_fractional_estimate_does_not_break_the_view(
    settings: Settings, progress_events: dict
) -> None:
    """The regression: yt-dlp's fragment extrapolation is a float.

    `snapshot()` builds the pydantic JobView, which refuses a float with a
    fractional part. Before the fix this raised ValidationError, and because
    the bad value stayed on the in-memory Job, every subsequent
    GET /api/jobs returned 500 for every job until the process restarted.
    """
    seen: list[int | None] = []

    def runner(job: Job, manager: JobManager) -> None:
        from saveme.downloader import DownloadRunner

        hook = DownloadRunner(manager.settings, manager.ffmpeg)._progress_hook(job, manager)
        for event in progress_events["fractional_estimate"]:
            hook(dict(event))
            seen.append(manager.snapshot(job.id).total_bytes)
        manager.finish(job.id, JobStatus.COMPLETED)

    manager = make_manager(settings, runner)
    views, _ = manager.enqueue([item("https://example.com/v")], preset=FormatPreset.BEST)
    assert wait_for(lambda: manager.snapshot(views[0].id).status == "completed")
    assert seen == [992532349]


def test_fractional_eta_does_not_break_the_view(
    settings: Settings, progress_events: dict
) -> None:
    """Same defect, second field: `eta` is an exponentially smoothed float.

    It only escaped notice because pydantic accepts a float that happens to be
    whole (42.0) and rejects only a fractional one (42.7).
    """
    etas: list[int | None] = []

    def runner(job: Job, manager: JobManager) -> None:
        from saveme.downloader import DownloadRunner

        hook = DownloadRunner(manager.settings, manager.ffmpeg)._progress_hook(job, manager)
        for event in progress_events["fractional_estimate"]:
            hook(dict(event))
            etas.append(manager.snapshot(job.id).eta)
        manager.finish(job.id, JobStatus.COMPLETED)

    manager = make_manager(settings, runner)
    views, _ = manager.enqueue([item("https://example.com/v")], preset=FormatPreset.BEST)
    assert wait_for(lambda: manager.snapshot(views[0].id).status == "completed")
    assert etas == [861]


def test_fractional_estimate_is_still_flagged_as_an_estimate(
    settings: Settings, progress_events: dict
) -> None:
    """Rounding must not cost the estimate flag, or the UI shows a jumpy bar
    as though it were an exact total."""
    manager = make_manager(settings, replaying_runner(progress_events["fractional_estimate"]))
    views, _ = manager.enqueue([item("https://example.com/v")], preset=FormatPreset.BEST)
    job_id = views[0].id
    assert wait_for(lambda: manager.snapshot(job_id).status == "completed")
    assert manager.snapshot(job_id).total_is_estimate is True


def test_phase_is_labelled_from_codecs(settings: Settings, progress_events: dict) -> None:
    phases: list[str | None] = []

    def runner(job: Job, manager: JobManager) -> None:
        from saveme.downloader import DownloadRunner

        hook = DownloadRunner(manager.settings, manager.ffmpeg)._progress_hook(job, manager)
        for event in progress_events["merge_two_streams"]:
            hook(dict(event))
            phases.append(manager.snapshot(job.id).phase)
        manager.finish(job.id, JobStatus.COMPLETED)

    manager = make_manager(settings, runner)
    views, _ = manager.enqueue([item("https://example.com/v")], preset=FormatPreset.BEST)
    assert wait_for(lambda: manager.snapshot(views[0].id).status == "completed")
    assert "video" in phases and "audio" in phases


def test_postprocessing_state_is_visible(settings: Settings, progress_events: dict) -> None:
    """Otherwise a 40s ffmpeg merge looks exactly like a hang."""
    seen: list[tuple[str, str | None]] = []

    def runner(job: Job, manager: JobManager) -> None:
        from saveme.downloader import DownloadRunner

        real = DownloadRunner(manager.settings, manager.ffmpeg)
        pp = real._postprocessor_hook(job, manager)
        for event in progress_events["postprocess"]:
            pp(dict(event))
            snap = manager.snapshot(job.id)
            seen.append((snap.status, snap.postprocessor))
        manager.finish(job.id, JobStatus.COMPLETED)

    manager = make_manager(settings, runner)
    views, _ = manager.enqueue([item("https://example.com/v")], preset=FormatPreset.BEST)
    assert wait_for(lambda: manager.snapshot(views[0].id).status == "completed")
    assert seen[0] == ("postprocessing", "Merger")
    assert seen[1] == ("postprocessing", None)


def test_failure_records_error_and_finish_time(settings: Settings) -> None:
    manager = make_manager(settings, replaying_runner([], final=JobStatus.FAILED))
    views, _ = manager.enqueue([item("https://example.com/v")], preset=FormatPreset.BEST)
    job_id = views[0].id
    assert wait_for(lambda: manager.snapshot(job_id).status == "failed")
    snap = manager.snapshot(job_id)
    assert snap.error == "boom"
    assert snap.finished_at is not None


# -- cancellation ----------------------------------------------------------


def test_cancel_while_pending_never_starts_the_worker(settings: Settings) -> None:
    started = threading.Event()
    release = threading.Event()

    def blocking(job: Job, manager: JobManager) -> None:
        started.set()
        release.wait(5)
        manager.finish(job.id, JobStatus.COMPLETED)

    settings.max_concurrent_downloads = 1
    manager = make_manager(settings, blocking)
    first, _ = manager.enqueue([item("https://example.com/a")], preset=FormatPreset.BEST)
    assert started.wait(2)
    second, _ = manager.enqueue([item("https://example.com/b")], preset=FormatPreset.BEST)

    view = manager.cancel(second[0].id)
    assert view.status == "cancelled"
    release.set()
    assert wait_for(lambda: manager.snapshot(first[0].id).status == "completed")
    assert manager.snapshot(second[0].id).status == "cancelled"


def test_cancel_while_downloading_aborts_via_hook(settings: Settings) -> None:
    in_download = threading.Event()

    def runner(job: Job, manager: JobManager) -> None:
        from saveme.downloader import DownloadRunner, _Cancelled

        hook = DownloadRunner(manager.settings, manager.ffmpeg)._progress_hook(job, manager)
        try:
            for i in range(500):
                hook(
                    {
                        "status": "downloading",
                        "downloaded_bytes": i,
                        "total_bytes": 500,
                        "filename": "/tmp/x.mp4",
                        "info_dict": {},
                    }
                )
                in_download.set()
                time.sleep(0.005)
        except _Cancelled:
            manager.finish(job.id, JobStatus.CANCELLED, error="Cancelled.")
            return
        manager.finish(job.id, JobStatus.COMPLETED)

    manager = make_manager(settings, runner)
    views, _ = manager.enqueue([item("https://example.com/v")], preset=FormatPreset.BEST)
    job_id = views[0].id
    assert in_download.wait(2)
    manager.cancel(job_id)
    assert wait_for(lambda: manager.snapshot(job_id).status == "cancelled")
    assert manager.snapshot(job_id).percent < 100.0


def test_cancel_during_postprocessing_is_refused(settings: Settings) -> None:
    """ffmpeg is already a running subprocess; killing it leaves a broken file."""
    reached = threading.Event()
    release = threading.Event()

    def runner(job: Job, manager: JobManager) -> None:
        manager.update(job.id, status=JobStatus.POSTPROCESSING, postprocessor="Merger")
        reached.set()
        release.wait(5)
        manager.finish(job.id, JobStatus.COMPLETED)

    manager = make_manager(settings, runner)
    views, _ = manager.enqueue([item("https://example.com/v")], preset=FormatPreset.BEST)
    assert reached.wait(2)
    with pytest.raises(JobConflictError, match="postprocessing"):
        manager.cancel(views[0].id)
    release.set()


def test_cancel_terminal_job_conflicts(settings: Settings) -> None:
    manager = make_manager(settings, replaying_runner([]))
    views, _ = manager.enqueue([item("https://example.com/v")], preset=FormatPreset.BEST)
    job_id = views[0].id
    assert wait_for(lambda: manager.snapshot(job_id).status == "completed")
    with pytest.raises(JobConflictError):
        manager.cancel(job_id)


def test_partial_cleanup_only_touches_this_jobs_files(
    settings: Settings, tmp_path: Path
) -> None:
    from saveme.downloader import DownloadRunner

    settings.download_dir.mkdir(parents=True, exist_ok=True)
    mine = settings.download_dir / "target.mp4.part"
    fragment = settings.download_dir / "target.mp4.part-Frag3"
    theirs = settings.download_dir / "someone-else.mp4.part"
    finished = settings.download_dir / "target.mp4"
    for f in (mine, fragment, theirs, finished):
        f.write_bytes(b"x")

    job = Job(id="j1", url="https://example.com/v", preset=FormatPreset.BEST)
    job.filename = "target.mp4"
    DownloadRunner(settings)._cleanup_partials(job)

    assert not mine.exists()
    assert not fragment.exists(), "fragment files belong to this job too"
    assert theirs.exists(), "concurrent jobs keep fragments in the same directory"
    assert finished.exists(), "cleanup must never touch a completed file"


# -- state machine invariants ---------------------------------------------


def test_terminal_state_is_final(settings: Settings) -> None:
    manager = make_manager(settings, replaying_runner([]))
    views, _ = manager.enqueue([item("https://example.com/v")], preset=FormatPreset.BEST)
    job_id = views[0].id
    assert wait_for(lambda: manager.snapshot(job_id).status == "completed")
    before = manager.snapshot(job_id)

    manager.update(job_id, status=JobStatus.DOWNLOADING, percent=12.5)
    manager.finish(job_id, JobStatus.FAILED, error="nope")

    after = manager.snapshot(job_id)
    assert after.status == "completed"
    assert after.percent == before.percent
    assert after.error is None


def test_unknown_job_raises(settings: Settings) -> None:
    manager = make_manager(settings, replaying_runner([]))
    with pytest.raises(JobNotFoundError):
        manager.get_job("nope")
    assert manager.snapshot("nope") is None


def test_remove_requires_terminal(settings: Settings) -> None:
    release = threading.Event()
    started = threading.Event()

    def runner(job: Job, manager: JobManager) -> None:
        started.set()
        release.wait(5)
        manager.finish(job.id, JobStatus.COMPLETED)

    manager = make_manager(settings, runner)
    views, _ = manager.enqueue([item("https://example.com/v")], preset=FormatPreset.BEST)
    assert started.wait(2)
    with pytest.raises(JobConflictError):
        manager.remove(views[0].id)
    release.set()
    assert wait_for(lambda: manager.snapshot(views[0].id).status == "completed")
    manager.remove(views[0].id)
    assert manager.snapshot(views[0].id) is None


# -- concurrency and batching ---------------------------------------------


def test_concurrency_limit_is_respected(settings: Settings) -> None:
    settings.max_concurrent_downloads = 2
    running = 0
    peak = 0
    lock = threading.Lock()
    release = threading.Event()

    def runner(job: Job, manager: JobManager) -> None:
        nonlocal running, peak
        with lock:
            running += 1
            peak = max(peak, running)
        release.wait(5)
        with lock:
            running -= 1
        manager.finish(job.id, JobStatus.COMPLETED)

    manager = make_manager(settings, runner)
    views, batch = manager.enqueue(
        [item(f"https://example.com/{i}") for i in range(5)],
        preset=FormatPreset.BEST,
    )
    assert batch is not None
    assert all(v.batch_id == batch for v in views)

    assert wait_for(lambda: running == 2, timeout=3)
    time.sleep(0.2)
    assert peak <= 2, f"pool ran {peak} downloads at once with a limit of 2"
    release.set()
    assert wait_for(
        lambda: all(manager.snapshot(v.id).status == "completed" for v in views), timeout=5
    )


def test_thread_safety_of_snapshots(settings: Settings) -> None:
    """Snapshots must be copies. Handing out live Job objects produces torn
    reads: downloaded_bytes from one instant, total_bytes from another."""
    manager = JobManager(settings=settings, ffmpeg=None, runner=lambda job, mgr: None)
    job = Job(id="j1", url="https://example.com/v", preset=FormatPreset.BEST)
    job.total_bytes = 1000
    manager._jobs[job.id] = job

    stop = threading.Event()
    errors: list[BaseException] = []

    def writer() -> None:
        try:
            i = 0
            while not stop.is_set():
                i = (i + 1) % 1001
                manager.update(job.id, downloaded_bytes=i, percent=i / 10.0)
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=writer, daemon=True) for _ in range(4)]
    for t in threads:
        t.start()
    try:
        for _ in range(1000):
            snap = manager.snapshot(job.id)
            assert snap is not None
            assert 0 <= snap.downloaded_bytes <= snap.total_bytes
            assert 0.0 <= snap.percent <= 100.0
    finally:
        stop.set()
        for t in threads:
            t.join(2)
    assert not errors


# -- ffmpeg gating and warnings -------------------------------------------


@pytest.mark.parametrize("preset", [FormatPreset.AUDIO_MP3, FormatPreset.AUDIO_M4A])
def test_audio_presets_rejected_without_ffmpeg(
    settings: Settings, ffmpeg_missing, preset: FormatPreset
) -> None:
    manager = make_manager(settings, replaying_runner([]), ffmpeg=ffmpeg_missing)
    with pytest.raises(FFmpegRequiredError):
        manager.enqueue([item("https://example.com/v")], preset=preset)


def test_video_preset_warns_but_proceeds_without_ffmpeg(
    settings: Settings, ffmpeg_missing
) -> None:
    """Refusing video downloads outright would be user-hostile; degrade instead."""
    manager = make_manager(settings, replaying_runner([]), ffmpeg=ffmpeg_missing)
    views, _ = manager.enqueue([item("https://example.com/v")], preset=FormatPreset.BEST)
    assert any("ffmpeg" in w for w in views[0].warnings)


# -- listing and pruning ---------------------------------------------------


def test_since_version_returns_only_changed_jobs(settings: Settings) -> None:
    manager = make_manager(settings, replaying_runner([]))
    views, _ = manager.enqueue([item("https://example.com/v")], preset=FormatPreset.BEST)
    job_id = views[0].id
    assert wait_for(lambda: manager.snapshot(job_id).status == "completed")

    _, max_version, _, _ = manager.list_jobs()
    fresh, _, _, _ = manager.list_jobs(since_version=max_version)
    assert fresh == []

    manager.enqueue([item("https://example.com/w")], preset=FormatPreset.BEST)
    fresh, _, _, _ = manager.list_jobs(since_version=max_version)
    assert len(fresh) == 1


def test_clear_completed_leaves_active_jobs(settings: Settings) -> None:
    release = threading.Event()
    started = threading.Event()

    def runner(job: Job, manager: JobManager) -> None:
        started.set()
        release.wait(5)
        manager.finish(job.id, JobStatus.COMPLETED)

    settings.max_concurrent_downloads = 1
    manager = make_manager(settings, runner)
    done, _ = manager.enqueue([item("https://example.com/a")], preset=FormatPreset.BEST)
    assert started.wait(2)
    release.set()
    assert wait_for(lambda: manager.snapshot(done[0].id).status == "completed")

    started.clear()
    release.clear()
    active, _ = manager.enqueue([item("https://example.com/b")], preset=FormatPreset.BEST)
    assert started.wait(2)

    assert manager.clear_completed() == 1
    assert manager.snapshot(done[0].id) is None
    assert manager.snapshot(active[0].id) is not None
    release.set()


def test_prune_drops_only_old_terminal_jobs(settings: Settings) -> None:
    settings.job_retention_hours = 0.0001
    manager = make_manager(settings, replaying_runner([]))
    views, _ = manager.enqueue([item("https://example.com/v")], preset=FormatPreset.BEST)
    assert wait_for(lambda: manager.snapshot(views[0].id).status == "completed")
    time.sleep(0.5)
    assert manager.prune() == 1
    assert manager.snapshot(views[0].id) is None


def test_terminal_set_matches_enum() -> None:
    assert {JobStatus.COMPLETED, JobStatus.FAILED, JobStatus.CANCELLED} == TERMINAL
    assert JobStatus.DOWNLOADING not in TERMINAL


# -- playlist entry selection ---------------------------------------------


def test_playlist_index_selects_a_single_entry(settings: Settings) -> None:
    """Many extractors report the containing page as the URL of *every* entry.
    Without playlist_items each job would re-download the whole page, and
    concurrent jobs would race on the same output files."""
    from saveme.downloader import DownloadRunner

    manager = make_manager(settings, lambda job, mgr: None)
    views, _ = manager.enqueue(
        [
            DownloadItem(url="https://example.com/page", title="One", playlist_index=1),
            DownloadItem(url="https://example.com/page", title="Two", playlist_index=2),
        ],
        preset=FormatPreset.BEST,
        playlist_title="Gallery",
    )
    runner = DownloadRunner(settings, manager.ffmpeg)
    opts = [runner.build_opts(manager.get_job(v.id), manager) for v in views]

    assert [o["playlist_items"] for o in opts] == ["1", "2"]
    assert all(o["noplaylist"] is False for o in opts)
    # The playlist template must be in play so entries land in a subfolder.
    assert all("playlist_index" in o["outtmpl"]["default"] for o in opts)


def test_single_video_keeps_noplaylist(settings: Settings) -> None:
    from saveme.downloader import DownloadRunner

    manager = make_manager(settings, lambda job, mgr: None)
    views, _ = manager.enqueue(
        [item("https://example.com/v")], preset=FormatPreset.BEST
    )
    opts = DownloadRunner(settings, manager.ffmpeg).build_opts(
        manager.get_job(views[0].id), manager
    )
    assert opts["noplaylist"] is True
    assert "playlist_items" not in opts
    assert "playlist_index" not in opts["outtmpl"]["default"]


def test_output_path_found_inside_a_playlist_result(settings: Settings) -> None:
    """With playlist_items, yt-dlp returns a playlist-shaped dict and
    requested_downloads lives on the entry, not the top level."""
    from saveme.downloader import DownloadRunner

    runner = DownloadRunner(settings)
    nested = {
        "_type": "playlist",
        "title": "Gallery",
        "entries": [{"requested_downloads": [{"filepath": "/dl/Gallery/001 - One.mp4"}]}],
    }
    assert runner._resolve_output(nested) == "/dl/Gallery/001 - One.mp4"

    flat = {"requested_downloads": [{"filepath": "/dl/single.mp4"}]}
    assert runner._resolve_output(flat) == "/dl/single.mp4"
    assert runner._resolve_output({"_type": "playlist", "entries": []}) is None
