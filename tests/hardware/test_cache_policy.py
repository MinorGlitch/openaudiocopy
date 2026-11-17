"""Safe displacement geometry and direct configuration, independent of device timing."""

import random
from dataclasses import replace

import pytest

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode
from openaudiocopy.core.models.disc import DiscLayout, DiscTrack, TrackKind
from openaudiocopy.core.models.units import SectorAddress, SectorCount
from openaudiocopy.devices.hardware import HardwareService
from openaudiocopy.devices.hardware.cache import (
    CacheDirection,
    CachePlanner,
    SectorRead,
)
from openaudiocopy.devices.hardware.capabilities import (
    CacheMethod,
    CacheRule,
)

from .cache_fakes import CachedBackend


def test_detection_can_require_each_direction_without_changing_runtime_selection() -> (
    None
):
    layout = DiscLayout(
        "audio", (DiscTrack(1, SectorAddress(0), SectorAddress(72)),), SectorAddress(72)
    )
    rule = CacheRule(CacheMethod.DISPLACE, SectorCount(8), SectorCount(4))
    target = SectorRead(SectorAddress(30), SectorCount(1))
    before = (
        CachePlanner()
        .plan(layout, target, rule, SectorCount(4), direction=CacheDirection.BEFORE)
        .reads
    )
    after = (
        CachePlanner()
        .plan(layout, target, rule, SectorCount(4), direction=CacheDirection.AFTER)
        .reads
    )

    assert before == (
        SectorRead(SectorAddress(18), SectorCount(4)),
        SectorRead(SectorAddress(22), SectorCount(4)),
    )
    assert after == (
        SectorRead(SectorAddress(35), SectorCount(4)),
        SectorRead(SectorAddress(39), SectorCount(4)),
    )
    assert CachePlanner().plan(layout, target, rule, SectorCount(4)).reads == after
    assert (
        CachePlanner()
        .plan(
            layout, SectorRead(SectorAddress(30), SectorCount(16)), rule, SectorCount(4)
        )
        .reads
        == before
    )

    for edge, direction in ((0, CacheDirection.BEFORE), (71, CacheDirection.AFTER)):
        with pytest.raises(DeviceError) as caught:
            CachePlanner().plan(
                layout,
                SectorRead(SectorAddress(edge), SectorCount(1)),
                rule,
                SectorCount(4),
                direction=direction,
            )
        assert caught.value.code == DeviceErrorCode.UNSUPPORTED


def test_displacement_respects_audio_extents_read_ahead_and_command_limits() -> None:
    layout = DiscLayout(
        "mixed",
        (
            DiscTrack(1, SectorAddress(0), SectorAddress(12)),
            DiscTrack(2, SectorAddress(12), SectorAddress(16), TrackKind.DATA),
            DiscTrack(3, SectorAddress(20), SectorAddress(40)),
        ),
        SectorAddress(40),
    )
    rng = random.Random(8345)
    for _ in range(200):
        start = rng.choice([*range(0, 9), *range(20, 37)])
        count = rng.randint(1, 3)
        ahead = rng.randint(0, 3)
        needed = rng.randint(1, 9)
        maximum = rng.randint(1, 4)
        rule = CacheRule(CacheMethod.DISPLACE, SectorCount(needed), SectorCount(ahead))
        reads = (
            CachePlanner()
            .plan(
                layout,
                SectorRead(SectorAddress(start), SectorCount(count)),
                rule,
                SectorCount(maximum),
            )
            .reads
        )
        sectors = [
            position for read in reads for position in range(read.start, read.end)
        ]
        assert len(sectors) == len(set(sectors)) == needed
        assert sectors == list(range(sectors[0], sectors[0] + needed))
        assert all(1 <= read.count <= maximum for read in reads)
        assert all(
            position < start - ahead or position >= start + count + ahead
            for position in sectors
        )
        assert all(0 <= position < 12 or 20 <= position < 40 for position in sectors)


@pytest.mark.parametrize("ahead", [0, 2])
def test_uncached_votes_require_a_complete_displacement_sequence(ahead: int) -> None:
    backend = CachedBackend(capacity=3, read_ahead=ahead)
    backend.corrupt_first.add(10)
    token = CancellationToken()
    drive = (
        HardwareService(backend)
        .load(backend.info.identifier, token)
        .with_cache_rule(backend.cache_rule())
    )
    with drive.open(drive.layout.media_id) as session:
        first = session.read(SectorAddress(10), SectorCount(1), token)
        again = session.read(SectorAddress(10), SectorCount(1), token)
        assert first.pcm == again.pcm != backend.raw[10 * 2352 : 11 * 2352]
        assert not first.fresh and first.acquisition_id is None
        corrected = session.read(
            SectorAddress(10), SectorCount(1), token, bypass_cache=True
        )
        assert corrected.pcm == backend.raw[10 * 2352 : 11 * 2352]
        assert corrected.fresh and corrected.acquisition_id == 1
        repeated = session.read(
            SectorAddress(10), SectorCount(1), token, bypass_cache=True
        )
        assert repeated.fresh and repeated.acquisition_id == 2
    assert backend.physical_reads[10] == 3


@pytest.mark.parametrize("failure", ["short", "read", "cancel", "media"])
def test_failed_or_interrupted_displacement_cannot_acquire_target(failure: str) -> None:
    backend = CachedBackend(capacity=12)
    token = CancellationToken()
    drive = (
        HardwareService(backend)
        .load(backend.info.identifier, token)
        .with_cache_rule(backend.cache_rule())
    )
    if failure == "short":
        backend.short_at = 1
    elif failure == "read":
        backend.fail_at = 1
    elif failure == "cancel":
        backend.after_read = token.cancel
    else:
        backend.after_read = lambda: setattr(
            backend, "snapshot", replace(backend.snapshot, generation="new")
        )
    error = JobCancelled if failure == "cancel" else DeviceError
    with pytest.raises(error), drive.open(drive.layout.media_id) as session:
        session.read(SectorAddress(10), SectorCount(1), token, bypass_cache=True)
    assert len(backend.log) == 1 and not backend.log[0][0] <= 10 < sum(backend.log[0])
    assert all(connection.closed for connection in backend.connections)


def test_retry_starts_a_new_complete_displacement() -> None:
    backend = CachedBackend(capacity=12)
    backend.fail_at = 2
    token = CancellationToken()
    drive = (
        HardwareService(backend)
        .load(backend.info.identifier, token)
        .with_cache_rule(backend.cache_rule())
    )
    with drive.open(drive.layout.media_id) as session:
        with pytest.raises(DeviceError):
            session.read(SectorAddress(10), SectorCount(1), token, bypass_cache=True)
        result = session.read(
            SectorAddress(10), SectorCount(1), token, bypass_cache=True
        )
        assert result.fresh and result.acquisition_id == 1
    # The new attempt still reads the entire eviction window, rather than
    # counting the old successful prefix. A failed range needs smaller packets.
    first_window = backend.log[:2]
    retry_window = backend.log[2:-1]
    assert sum(count for _, count in retry_window) == backend.capacity
    failed_start, failed_count = first_window[-1]
    assert all(
        count < failed_count
        or start + count <= failed_start
        or start >= failed_start + failed_count
        for start, count in retry_window
    )


@pytest.mark.parametrize(
    "field", ["device_id", "model", "firmware", "transport", "environment"]
)
def test_cache_configuration_cannot_follow_a_changed_identity(field: str) -> None:
    backend = CachedBackend()
    drive = (
        HardwareService(backend)
        .load(backend.info.identifier, CancellationToken())
        .with_cache_rule(backend.cache_rule())
    )
    assert backend.identity is not None
    backend.identity = replace(backend.identity, **{field: "changed"})
    with pytest.raises(DeviceError) as caught, drive.open(drive.layout.media_id):
        pytest.fail("A changed identity must prevent opening")
    assert caught.value.code == DeviceErrorCode.MEDIA_CHANGED
    assert backend.log == [] and all(
        connection.closed for connection in backend.connections
    )


def test_cache_configuration_is_direct_reversible_and_shares_the_device_lock() -> None:
    backend = CachedBackend()
    drive = HardwareService(backend).load(backend.info.identifier, CancellationToken())
    assert not drive.info.supports_fresh_reads and not drive.info.supports_cache_bypass
    configured = drive.with_cache_rule(backend.cache_rule())
    assert (
        configured.info.supports_fresh_reads and configured.info.requires_cache_bypass
    )
    assert not configured.info.supports_c2
    assert configured.identity == drive.identity
    assert configured.with_cache_rule(None).info == drive.info
    with drive.open(drive.layout.media_id):
        with (
            pytest.raises(DeviceError) as caught,
            configured.open(configured.layout.media_id),
        ):
            pytest.fail(
                "Configuring a drive must not allow a second concurrent session"
            )
        assert caught.value.code == DeviceErrorCode.BUSY


def test_missing_safe_window_does_not_fall_back_to_a_cached_vote() -> None:
    backend = CachedBackend(capacity=72)
    token = CancellationToken()
    drive = (
        HardwareService(backend)
        .load(backend.info.identifier, token)
        .with_cache_rule(backend.cache_rule())
    )
    with (
        drive.open(drive.layout.media_id) as session,
        pytest.raises(DeviceError) as caught,
    ):
        session.read(SectorAddress(10), SectorCount(1), token, bypass_cache=True)
    assert caught.value.code == DeviceErrorCode.UNSUPPORTED and backend.log == []


def test_firmware_change_releases_resources_and_rejects_old_configuration() -> None:
    backend = CachedBackend()
    token = CancellationToken()
    drive = (
        HardwareService(backend)
        .load(backend.info.identifier, token)
        .with_cache_rule(backend.cache_rule())
    )
    assert backend.identity is not None
    backend.identity = replace(backend.identity, firmware="new")
    with pytest.raises(DeviceError) as caught, drive.open(drive.layout.media_id):
        pytest.fail("Old configuration must not survive a firmware change")
    assert caught.value.code == DeviceErrorCode.MEDIA_CHANGED
    assert all(connection.closed for connection in backend.connections)
