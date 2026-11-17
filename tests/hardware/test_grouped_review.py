"""Independent grouped-read checks using synthetic native caches and failures."""

from dataclasses import replace

import pytest

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.devices import (
    DeviceError,
    DeviceErrorCode,
    ReadBlock,
    ReadRequest,
)
from openaudiocopy.core.models.units import SectorAddress, SectorCount
from openaudiocopy.devices.hardware import HardwareService
from openaudiocopy.devices.hardware.cache import CachePlanner, SectorRead
from openaudiocopy.devices.hardware.session import HardwareSession

from .cache_fakes import CachedBackend

REQUESTS = tuple(
    ReadRequest(start=SectorAddress(start), count=SectorCount(8))
    for start in (20, 26, 32)
)


class FifoBackend(CachedBackend):
    """Reading a resident sector does not change its eviction order."""

    def sector(self, position: int) -> bytes:
        if position in self.cache:
            return self.cache[position]
        return super().sector(position)


def assert_exact(backend: CachedBackend, blocks: list[ReadBlock]) -> None:
    for block in blocks:
        start = block.start * 2352
        assert block.pcm == backend.raw[start : start + len(block.pcm)]
        assert block.fresh
        assert block.acquisition_id is not None


@pytest.mark.parametrize("read_ahead", (0, 2))
@pytest.mark.parametrize("resident_sectors", (1, 4, 7))
@pytest.mark.parametrize("target", (20, 26, 38))
def test_sweeps_evict_corrupt_group_audio_from_prepopulated_fifo(
    read_ahead: int,
    resident_sectors: int,
    target: int,
) -> None:
    backend = FifoBackend(capacity=8, read_ahead=read_ahead)
    cancel = CancellationToken()
    # Sixteen consecutive sectors evict all earlier entries from this FIFO,
    # including when some displacement sectors are already resident.
    rule = replace(backend.cache_rule(), eviction_sectors=SectorCount(16))
    drive = (
        HardwareService(backend)
        .load(backend.info.identifier, cancel)
        .with_cache_rule(rule)
    )
    displacement = (
        CachePlanner()
        .plan(
            drive.layout,
            SectorRead(start=SectorAddress(20), count=SectorCount(20)),
            rule,
            drive.info.max_read_sectors,
        )
        .reads
    )

    for address in range(
        displacement[0].start, displacement[0].start + resident_sectors
    ):
        backend.sector(address)
    backend.corrupt_first.add(target)
    assert backend.sector(target) != backend.raw[target * 2352 : (target + 1) * 2352]

    previous_ids: set[int | None] = set()
    blocks: list[ReadBlock] = []
    with drive.open(drive.layout.media_id) as session:
        assert isinstance(session, HardwareSession)
        for _ in range(3):
            physical_reads = backend.physical_reads[target]
            blocks.clear()
            session.read_group(
                REQUESTS,
                cancel,
                bypass_cache=True,
                before_read=lambda _: None,
                received=lambda _, block: blocks.append(block),
            )

            assert len(blocks) == len(REQUESTS)
            assert_exact(backend, blocks)
            assert backend.physical_reads[target] > physical_reads
            acquisition_ids = {block.acquisition_id for block in blocks}
            assert len(acquisition_ids) == 1
            assert acquisition_ids.isdisjoint(previous_ids)
            previous_ids.update(acquisition_ids)


@pytest.mark.parametrize("failure", ("short", "read"))
def test_failed_group_stops_and_retry_displaces_again(failure: str) -> None:
    backend = CachedBackend(capacity=4)
    cancel = CancellationToken()
    drive = (
        HardwareService(backend)
        .load(backend.info.identifier, cancel)
        .with_cache_rule(backend.cache_rule())
    )
    # One displacement command and one valid packet precede the failed packet.
    if failure == "short":
        backend.short_at = 3
    else:
        backend.fail_at = 3

    with drive.open(drive.layout.media_id) as session:
        assert isinstance(session, HardwareSession)
        delivered: list[ReadBlock] = []
        with pytest.raises(DeviceError) as caught:
            session.read_group(
                REQUESTS,
                cancel,
                bypass_cache=True,
                before_read=lambda _: None,
                received=lambda _, block: delivered.append(block),
            )
        assert caught.value.code == DeviceErrorCode.READ_FAILED
        assert [block.start for block in delivered] == [20]
        assert len(backend.log) == 3

        backend.short_at = None
        backend.fail_at = None
        previous_commands = len(backend.log)
        retried: list[ReadBlock] = []
        session.read_group(
            REQUESTS,
            cancel,
            bypass_cache=True,
            before_read=lambda _: None,
            received=lambda _, block: retried.append(block),
        )

    assert len(retried) == len(REQUESTS)
    assert_exact(backend, retried)
    assert {block.acquisition_id for block in delivered}.isdisjoint(
        block.acquisition_id for block in retried
    )
    assert len({block.acquisition_id for block in retried}) == 1
    assert backend.log[previous_commands] == backend.log[0]
    assert backend.log[previous_commands + 1 :] == [(20, 8), (26, 8), (32, 8)]


@pytest.mark.parametrize("removed", (False, True))
def test_media_change_prevents_delivery_and_invalidates_session(removed: bool) -> None:
    backend = CachedBackend(capacity=4)
    cancel = CancellationToken()
    drive = (
        HardwareService(backend)
        .load(backend.info.identifier, cancel)
        .with_cache_rule(backend.cache_rule())
    )

    def change_media() -> None:
        if len(backend.log) == 3:
            if removed:
                backend.error = DeviceErrorCode.NO_MEDIA
            else:
                backend.snapshot = replace(backend.snapshot, generation="replacement")

    backend.after_read = change_media
    with drive.open(drive.layout.media_id) as session:
        assert isinstance(session, HardwareSession)
        delivered: list[ReadBlock] = []
        with pytest.raises(DeviceError) as caught:
            session.read_group(
                REQUESTS,
                cancel,
                bypass_cache=True,
                before_read=lambda _: None,
                received=lambda _, block: delivered.append(block),
            )
        assert caught.value.code == DeviceErrorCode.MEDIA_CHANGED
        assert [block.start for block in delivered] == [20]
        assert len(backend.log) == 3

        with pytest.raises(DeviceError) as subsequent:
            session.read(SectorAddress(20), SectorCount(8), cancel, bypass_cache=True)
        assert subsequent.value.code == DeviceErrorCode.MEDIA_CHANGED
        assert len(backend.log) == 3


@pytest.mark.parametrize("cancel_after", (0, 2))
def test_received_callback_can_cancel_including_the_last_packet(
    cancel_after: int,
) -> None:
    backend = CachedBackend(capacity=4)
    cancel = CancellationToken()
    drive = (
        HardwareService(backend)
        .load(backend.info.identifier, cancel)
        .with_cache_rule(backend.cache_rule())
    )
    delivered: list[ReadBlock] = []

    def received(index: int, block: ReadBlock) -> None:
        delivered.append(block)
        if index == cancel_after:
            cancel.cancel()

    with drive.open(drive.layout.media_id) as session:
        assert isinstance(session, HardwareSession)
        with pytest.raises(JobCancelled):
            session.read_group(
                REQUESTS,
                cancel,
                bypass_cache=True,
                before_read=lambda _: None,
                received=received,
            )

    assert len(delivered) == cancel_after + 1
    assert len(backend.log) == cancel_after + 2


def test_short_disc_falls_back_without_charging_an_unavailable_sweep() -> None:
    backend = CachedBackend(capacity=16)
    cancel = CancellationToken()
    rule = backend.cache_rule()
    drive = (
        HardwareService(backend)
        .load(backend.info.identifier, cancel)
        .with_cache_rule(rule)
    )
    requests = tuple(
        ReadRequest(start=SectorAddress(start), count=SectorCount(8))
        for start in range(0, 64, 8)
    )
    # Only eight sectors remain outside the union, fewer than eviction needs.
    with pytest.raises(DeviceError) as unavailable:
        CachePlanner().plan(
            drive.layout,
            SectorRead(start=SectorAddress(0), count=SectorCount(64)),
            rule,
            drive.info.max_read_sectors,
        )
    assert unavailable.value.code == DeviceErrorCode.UNSUPPORTED

    attempts: list[int] = []
    delivered: list[ReadBlock] = []
    with drive.open(drive.layout.media_id) as session:
        assert isinstance(session, HardwareSession)
        session.read_group(
            requests,
            cancel,
            bypass_cache=True,
            before_read=attempts.append,
            received=lambda _, block: delivered.append(block),
        )

    assert attempts == list(range(len(requests)))
    assert len(delivered) == len(requests)
    assert_exact(backend, delivered)
    assert len({block.acquisition_id for block in delivered}) == len(requests)
