"""Independent freshness checks for repeated use of a completed clearing window."""

from dataclasses import replace

import pytest

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.devices import (
    AudioDrive,
    DeviceError,
    DeviceErrorCode,
)
from openaudiocopy.core.models.units import SectorAddress, SectorCount
from openaudiocopy.devices.hardware import HardwareService
from openaudiocopy.devices.hardware.cache import SectorRead
from openaudiocopy.devices.hardware.session import HardwareSession

from .cache_fakes import CachedBackend, FifoBackend, cache_planner


def prepare(backend: CachedBackend) -> tuple[AudioDrive, CancellationToken]:
    token = CancellationToken()
    backend.fail_at = 1
    rule = replace(backend.cache_rule(), eviction_sectors=SectorCount(16))
    drive = HardwareService(backend).load(backend.info.identifier, token)
    return drive.with_cache_rule(rule), token


def establish_window(session: HardwareSession, token: CancellationToken) -> None:
    """Fail the window before sector 50 once, so the one after it is remembered."""
    block = session.read(SectorAddress(50), SectorCount(1), token, bypass_cache=True)
    assert block.fresh and block.acquisition_id == 1
    assert session._cache_planner.readable_ranges == (
        SectorRead(SectorAddress(53), SectorCount(16)),
    )


def test_preferred_window_releases_at_failed_region_boundary() -> None:
    backend = CachedBackend(capacity=8, read_ahead=2)
    drive, _ = prepare(backend)
    rule = replace(backend.cache_rule(), eviction_sectors=SectorCount(16))
    previous = SectorRead(SectorAddress(2), SectorCount(16))
    failure = SectorRead(SectorAddress(23), SectorCount(8))
    starts = []
    for target in (48, 49):
        reads = (
            cache_planner(readable=(previous,), failed=(failure,))
            .plan(
                drive.layout,
                SectorRead(SectorAddress(target), SectorCount(1)),
                rule,
                SectorCount(8),
            )
            .reads
        )
        assert sum(read.count for read in reads) == 16
        starts.append(reads[0].start)

    # The window before sector 49 begins where the failed read ends, so the
    # ordinary choice applies again.
    assert starts == [2, 31]


@pytest.mark.parametrize("fifo", [False, True])
@pytest.mark.parametrize("resident", [0, 1, 4, 7])
def test_reused_window_evicts_partly_resident_fifo_and_lru_audio(
    fifo: bool, resident: int
) -> None:
    backend_type = FifoBackend if fifo else CachedBackend
    backend = backend_type(capacity=8, read_ahead=2)
    drive, token = prepare(backend)
    with drive.open(drive.layout.media_id) as session:
        assert isinstance(session, HardwareSession)
        establish_window(session, token)
        clearing = backend.log[-3:-1]
        assert sum(count for _, count in clearing) == 16
        window_start = clearing[0][0]

        for index, target in enumerate((32, 40, 48)):
            acquisition = 2 + index * 2
            backend.corrupt_first.add(target)
            expected = backend.raw[target * 2352 : (target + 1) * 2352]
            # Clearing is owed only to audio the session has returned, so the
            # damaged first read reaches the caller through the session.
            returned = session.read(SectorAddress(target), SectorCount(1), token)
            assert returned.pcm != expected and not returned.fresh

            # The drive holds the start of the clearing window and that copy.
            backend.cache.clear()
            for position in range(window_start, window_start + resident):
                backend.sector(position)
            backend.cache[target] = returned.pcm
            initial_physical = backend.physical_reads[target]
            previous_commands = len(backend.log)
            delivered = session.read(
                SectorAddress(target), SectorCount(1), token, bypass_cache=True
            )
            assert backend.log[previous_commands : previous_commands + 2] == clearing
            assert len(backend.log) - previous_commands == 3
            assert delivered.pcm == expected
            assert backend.physical_reads[target] > initial_physical
            assert delivered.fresh
            assert delivered.acquisition_id == acquisition

            # The immediately repeated read must physically acquire target audio
            # again, although the previous clearing window is already cached.
            initial_physical = backend.physical_reads[target]
            repeated = session.read(
                SectorAddress(target), SectorCount(1), token, bypass_cache=True
            )
            assert repeated.pcm == expected and repeated.fresh
            assert repeated.acquisition_id == acquisition + 1
            assert backend.physical_reads[target] > initial_physical


@pytest.mark.parametrize("failure", ["short", "read", "cancel", "media"])
def test_incomplete_reused_window_never_delivers_audio_or_freshness(
    failure: str,
) -> None:
    backend = FifoBackend(capacity=8, read_ahead=2)
    drive, token = prepare(backend)
    with drive.open(drive.layout.media_id) as session:
        assert isinstance(session, HardwareSession)
        establish_window(session, token)
        # A new read of sector 40 is cleared once the session has returned it.
        session.read(SectorAddress(40), SectorCount(1), token)
        assert backend.physical_reads[40] == 1

        before = len(backend.log)
        failure_at = before + 2
        original_snapshot = backend.snapshot
        if failure == "read":
            backend.fail_at = failure_at
        elif failure == "short":
            backend.short_at = failure_at
        else:

            def interrupt() -> None:
                if len(backend.log) != failure_at:
                    return
                if failure == "cancel":
                    token.cancel()
                else:
                    backend.snapshot = replace(
                        backend.snapshot, generation="other-insertion"
                    )

            backend.after_read = interrupt

        if failure in ("read", "short"):
            # The second packet of the reused window fails. The same
            # acquisition reads the sixteen sectors after the target whole.
            block = session.read(
                SectorAddress(40), SectorCount(1), token, bypass_cache=True
            )
            assert backend.log[before:] == [
                (53, 8),
                (61, 8),
                (43, 8),
                (51, 8),
                (40, 1),
            ]
            # The new window joins the packet that the failed one left.
            assert session._cache_planner.readable_ranges == (
                SectorRead(SectorAddress(43), SectorCount(18)),
            )
            assert block.fresh and block.acquisition_id == 2
            assert block.pcm == backend.raw[40 * 2352 : 41 * 2352]
            assert backend.physical_reads[40] == 2
            return

        with pytest.raises(JobCancelled if failure == "cancel" else DeviceError):
            session.read(SectorAddress(40), SectorCount(1), token, bypass_cache=True)
        assert len(backend.log) == failure_at
        assert backend.physical_reads[40] == 1
        backend.fail_at = backend.short_at = None
        backend.after_read = lambda: None
        backend.snapshot = original_snapshot
        before = len(backend.log)
        if failure == "media":
            with pytest.raises(DeviceError) as changed:
                session.read(
                    SectorAddress(40),
                    SectorCount(1),
                    CancellationToken(),
                    bypass_cache=True,
                )
            assert changed.value.code == DeviceErrorCode.MEDIA_CHANGED
            assert len(backend.log) == before
        else:
            block = session.read(
                SectorAddress(40),
                SectorCount(1),
                CancellationToken(),
                bypass_cache=True,
            )
            assert sum(count for _, count in backend.log[before:-1]) == 16
            assert block.fresh and block.acquisition_id == 2
            assert block.pcm == backend.raw[40 * 2352 : 41 * 2352]
            assert backend.physical_reads[40] == 2
