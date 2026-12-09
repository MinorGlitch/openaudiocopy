"""USB overhead and seek variation must not hide clearly measurable caching."""

from dataclasses import replace
from itertools import pairwise

import pytest
from support.scripted_drive import DetectionBackend

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.models.units import SectorAddress, SectorCount
from openaudiocopy.devices.hardware import HardwareService
from openaudiocopy.devices.hardware.detection.model import (
    DetectionProgress,
    DriveRecord,
    Outcome,
)
from openaudiocopy.devices.hardware.detection.run import detect
from openaudiocopy.devices.hardware.detection.strategy import configure


@pytest.mark.parametrize("outer_seconds", [0.012, 0.080])
def test_slow_usb_cache_hits_and_different_seek_times(outer_seconds: float) -> None:
    backend = DetectionBackend()
    backend.command_seconds = 0.004
    backend.outer_seek_seconds = outer_seconds
    token = CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, token)

    result = detect(drive, token, clock=backend.clock)

    assert result.cache.caching.outcome == Outcome.YES
    assert result.cache.rule is not None
    assert result.accurate_stream.outcome == Outcome.YES
    configured = configure(drive, DriveRecord(result))
    backend.cache.clear()
    backend.physical_reads[100] = 0
    backend.corrupt_first.add(100)
    with configured.open(configured.layout.media_id) as session:
        initial = session.read(SectorAddress(100), SectorCount(1), token)
        repeated = session.read(
            SectorAddress(100), SectorCount(1), token, bypass_cache=True
        )
    expected = backend.raw[100 * 2352 : 101 * 2352]
    assert initial.pcm != expected
    assert repeated.fresh and repeated.pcm == expected


def test_alignment_uses_music_between_silent_disc_edges() -> None:
    backend = DetectionBackend()
    silence = bytes(128 * 2352)
    backend.raw = silence + backend.raw[len(silence) : -len(silence)] + silence
    token = CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, token)

    result = detect(drive, token, clock=backend.clock)

    assert result.accurate_stream.outcome == Outcome.YES


def test_slow_ambiguous_cache_does_not_consume_other_stages() -> None:
    backend = DetectionBackend()
    backend.slow_cache = True
    # Slow enough that the cache test reaches its limit, while the test
    # positions' surroundings, 8 sectors a command, still fit their own.
    backend.command_seconds = 0.25
    updates: list[DetectionProgress] = []
    token = CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, token)

    result = detect(drive, token, clock=backend.clock, progress=updates.append)

    assert result.cache.caching.outcome == Outcome.INCONCLUSIVE
    assert result.cache.rule is None
    assert result.c2_support.outcome == Outcome.YES
    phases = {update.phase for update in updates}
    assert "Comparing read alignment" in phases
    assert backend.elapsed < 601
    assert all(left.reads <= right.reads for left, right in pairwise(updates))
    assert any(
        left.phase == right.phase and left.reads < right.reads
        for left, right in pairwise(updates)
    )


def test_progress_can_cancel_between_native_commands() -> None:
    backend = DetectionBackend()
    backend.command_seconds = 0.3
    token = CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, token)

    def stop(update: DetectionProgress) -> None:
        if update.reads:
            token.cancel()

    with pytest.raises(JobCancelled):
        detect(drive, token, clock=backend.clock, progress=stop)
    assert len(backend.log) == 1
    assert all(connection.closed for connection in backend.connections)


def test_small_cache_does_not_require_large_disc_sweeps() -> None:
    backend = DetectionBackend()
    # Keep the same PCM and cache, but let the adapter transfer 64 sectors.
    backend.info = replace(backend.info, max_read_sectors=SectorCount(64))
    token = CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, token)

    result = detect(drive, token, clock=backend.clock)

    assert result.cache.rule is not None
    assert sum(count for _, count in backend.log) < 10000


def test_confirmed_cache_survives_unfinished_eviction_tests(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from openaudiocopy.devices.hardware.detection.io import InconclusiveDetection

    def timeout(*_args: object, **_kwargs: object) -> bool:
        raise InconclusiveDetection("Cache-clearing time limit")

    monkeypatch.setattr(
        "openaudiocopy.devices.hardware.detection.cache._resident_window_trials",
        timeout,
    )
    backend = DetectionBackend()
    token = CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, token)

    result = detect(drive, token, clock=backend.clock)

    assert result.cache.caching.outcome == Outcome.YES
    assert result.cache.rule is None
    assert "did not finish" in result.cache.caching.reason
    assert not configure(drive, DriveRecord(result)).info.supports_fresh_reads
    assert result.c2_support.outcome == Outcome.YES
