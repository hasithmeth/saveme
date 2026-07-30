"""Real-network tests. Deselected by default; run with `pytest -m network`.

These are the only tests that prove the whole pipeline works against a live
site. Run them after every yt-dlp bump — that is when extractors break — but
keep them out of the default path so the suite stays fast and offline.
"""

from __future__ import annotations

import pytest

from saveme.config import Settings
from saveme.extractor import Extractor
from saveme.formats import FormatPreset
from saveme.jobs import JobManager, JobStatus
from saveme.models import DownloadItem
from saveme.system import detect_ffmpeg

pytestmark = pytest.mark.network

# Prefer a non-YouTube source: YouTube is the most aggressive about rate
# limiting and bot checks, which makes it the flakiest thing to pin a test to.
SINGLE_URL = "https://archive.org/details/BigBuckBunny_124"


@pytest.fixture
def net_settings(tmp_path) -> Settings:
    return Settings(
        download_dir=tmp_path / "downloads",
        download_root=tmp_path,
        runtime_config_path=tmp_path / "runtime.json",
        max_concurrent_downloads=1,
    )


async def test_extract_real_metadata(net_settings: Settings) -> None:
    result = await Extractor(net_settings).extract(SINGLE_URL)
    assert result.kind in {"video", "playlist"}
    video = result.video or result.playlist.entries[0]
    assert video.id
    assert video.title and video.title != "Untitled"
    assert result.elapsed_ms >= 0


def test_download_smallest_audio_end_to_end(net_settings: Settings) -> None:
    """The one test that exercises extract -> download -> file on disk."""
    from tests.test_jobs import wait_for  # noqa: PLC0415

    ffmpeg = detect_ffmpeg(net_settings)
    if not ffmpeg.available:
        pytest.skip("ffmpeg is required to convert audio")

    net_settings.download_dir.mkdir(parents=True, exist_ok=True)
    manager = JobManager(settings=net_settings, ffmpeg=ffmpeg)
    views, _ = manager.enqueue([DownloadItem(url=SINGLE_URL)], preset=FormatPreset.AUDIO_M4A)
    job_id = views[0].id

    assert wait_for(
        lambda: manager.snapshot(job_id).status
        in {s.value for s in (JobStatus.COMPLETED, JobStatus.FAILED, JobStatus.CANCELLED)},
        timeout=300,
        interval=1.0,
    )
    job = manager.snapshot(job_id)
    assert job.status == "completed", job.error
    assert job.output_path
    written = list(net_settings.download_dir.rglob("*"))
    files = [p for p in written if p.is_file()]
    assert files, "nothing was written to the download directory"
    assert files[0].stat().st_size > 0
