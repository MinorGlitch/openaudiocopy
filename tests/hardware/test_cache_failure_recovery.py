"""Cache failures change clearing geometry, not the audio acceptance policy."""

from dataclasses import replace

import pytest

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import CachePreparationError, DeviceErrorCode
from openaudiocopy.core.extraction.secure.reader import SecureReader
from openaudiocopy.core.models.disc import DiscLayout, DiscTrack
from openaudiocopy.core.models.recovery import (
    RecoveryQuality,
    RecoveryStatus,
    SecureSettings,
)
from openaudiocopy.core.models.units import (
    SampleFramePosition,
    SampleRange,
    SectorAddress,
    SectorCount,
)
from openaudiocopy.devices.hardware import HardwareService
from openaudiocopy.devices.hardware.cache import CachePlanner, SectorRead
from openaudiocopy.devices.hardware.capabilities import CacheMethod, CacheRule

from .cache_fakes import CachedBackend, cache_planner


def test_cache_failure_preserves_full_audio_requests_and_clean_acceptance() -> None:
    results = []
    for failure in (None, 1):
        backend = CachedBackend(capacity=8, read_ahead=2)
        backend.fail_at = failure
        cancel = CancellationToken()
        drive = HardwareService(backend).load(backend.info.identifier, cancel)
        drive = drive.with_cache_rule(backend.cache_rule())
        with drive.open(drive.layout.media_id) as session:
            reader = SecureReader(
                session,
                drive.info,
                SampleRange(SampleFramePosition(0), SampleFramePosition(72 * 588)),
                SecureSettings(align_reads=False, quality=RecoveryQuality.LOW),
            )
            result = reader.read(SectorAddress(20), SectorCount(8), cancel)
        assert result.pcm == backend.raw[20 * 2352 : 28 * 2352]
        assert reader.report.status == RecoveryStatus.CONSISTENT
        assert reader.report.recovered_ranges == ()
        assert (
            reader.report.read_errors
            == reader.report.cache_read_errors
            == bool(failure)
        )
        results.append((len(backend.log), reader.report.attempts))

    # One failed preparation adds one bounded acquisition attempt. It does not
    # turn two clean PCM observations into six-read recovery for two children.
    assert results == [(6, 4), (9, 5)]


def test_cache_exception_preserves_failed_command_and_cause() -> None:
    backend = CachedBackend(capacity=8)
    backend.fail_at = 1
    cancel = CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, cancel)
    drive = drive.with_cache_rule(backend.cache_rule())
    with (
        drive.open(drive.layout.media_id) as session,
        pytest.raises(CachePreparationError) as failure,
    ):
        session.read(SectorAddress(20), SectorCount(8), cancel, bypass_cache=True)
    error = failure.value
    assert error.code == DeviceErrorCode.READ_FAILED
    assert (error.start, error.count) == backend.log[0]
    assert error.__cause__ is not None
    assert "Cache clearing" in str(error)
    assert backend.physical_reads[20] == 0


def large_layout() -> DiscLayout:
    return DiscLayout(
        "large",
        (DiscTrack(1, SectorAddress(0), SectorAddress(300_000)),),
        SectorAddress(300_000),
    )


@pytest.mark.parametrize("packet_limit", [1, 2, 4, 8, 16, 32])
@pytest.mark.parametrize("target_start", [0, 20_000, 299_999])
def test_local_packet_limit_is_learned_within_one_round_on_a_large_disc(
    packet_limit: int, target_start: int
) -> None:
    layout = large_layout()
    target = SectorRead(SectorAddress(target_start), SectorCount(1))
    rule = CacheRule(CacheMethod.DISPLACE, SectorCount(512), SectorCount(32))
    failed = []
    for _ in range(16):
        reads = (
            cache_planner(failed=tuple(failed))
            .plan(layout, target, rule, SectorCount(64))
            .reads
        )
        assert sum(read.count for read in reads) == 512
        assert all(
            read.end <= target.start - 32 or read.start >= target.end + 32
            for read in reads
        )
        oversized = next((read for read in reads if read.count > packet_limit), None)
        if oversized is None:
            break
        failed.append(oversized)
    else:
        pytest.fail("Cache packet adaptation exhausted a round without a usable plan")
    assert len(failed) <= 12

    # A distant healthy area does not inherit that local smaller transfer size.
    other_start = 100_000 if target_start < 100_000 else 50_000
    distant = (
        cache_planner(failed=tuple(failed))
        .plan(
            layout,
            SectorRead(SectorAddress(other_start), SectorCount(1)),
            rule,
            SectorCount(64),
        )
        .reads
    )
    assert len(distant) == 8
    assert all(read.count == 64 for read in distant)


def test_isolated_failure_uses_other_side_without_shrinking_packets() -> None:
    layout = large_layout()
    target = SectorRead(SectorAddress(20_000), SectorCount(8))
    rule = CacheRule(CacheMethod.DISPLACE, SectorCount(512), SectorCount(32))
    initial = CachePlanner().plan(layout, target, rule, SectorCount(64)).reads
    retried = (
        cache_planner(failed=(initial[0],))
        .plan(layout, target, rule, SectorCount(64))
        .reads
    )
    assert len(retried) == 8
    assert all(read.count == 64 for read in retried)
    assert all(
        read.end <= initial[0].start or read.start >= initial[0].end for read in retried
    )


def test_unreadable_single_sector_is_excluded_without_global_packet_reduction() -> None:
    layout = large_layout()
    target = SectorRead(SectorAddress(20_000), SectorCount(8))
    rule = CacheRule(CacheMethod.DISPLACE, SectorCount(512), SectorCount(32))
    initial = CachePlanner().plan(layout, target, rule, SectorCount(64)).reads
    failed = replace(initial[0], count=SectorCount(1))
    retried = (
        cache_planner(failed=(failed,))
        .plan(layout, target, rule, SectorCount(64))
        .reads
    )
    assert len(retried) == 8
    assert all(not read.start <= failed.start < read.end for read in retried)


def test_command_diagnostics_distinguish_cache_failure_from_audio(
    caplog: pytest.LogCaptureFixture,
) -> None:
    import logging

    caplog.set_level(logging.DEBUG, logger="openaudiocopy.devices.hardware.acquisition")
    backend = CachedBackend(capacity=8)
    backend.fail_at = 1
    cancel = CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, cancel)
    drive = drive.with_cache_rule(backend.cache_rule())
    with drive.open(drive.layout.media_id) as session:
        with pytest.raises(CachePreparationError):
            session.read(SectorAddress(20), SectorCount(8), cancel, bypass_cache=True)
        session.read(SectorAddress(20), SectorCount(8), cancel, bypass_cache=True)

    records = [
        record.__dict__ for record in caplog.records if hasattr(record, "read_event")
    ]
    failed = next(record for record in records if record["read_event"] == "failed")
    assert failed["read_purpose"] == "cache"
    assert failed["error_code"] == DeviceErrorCode.READ_FAILED.value
    assert failed["elapsed_seconds"] >= 0
    assert (failed["start_sector"], failed["sector_count"]) == backend.log[0]
    returned = [record for record in records if record["read_event"] == "returned"]
    assert [record["read_purpose"] for record in returned] == ["cache", "audio"]
    assert returned[-1]["response_bytes"] == 8 * 2352
    started = [record for record in records if record["read_event"] == "started"]
    assert len(started) == len(backend.log)
