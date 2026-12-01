"""A session clears the cache only when its own reading has not evicted the audio.

The drive below is a sector cache that evicts the least recently used sector
and reads ahead. It labels every physical read of a sector, so a test can tell
whether audio a session calls new was returned to it before.
"""

import random

import pytest
from support.scripted_drive import CachedBackend

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import DeviceError
from openaudiocopy.core.models.units import SectorAddress, SectorCount
from openaudiocopy.devices.hardware import HardwareService
from openaudiocopy.devices.hardware.cache import SectorRead
from openaudiocopy.devices.hardware.capabilities import CacheMethod, CacheRule
from openaudiocopy.devices.hardware.read_history import ReadHistory

SECTOR = 2352
DISC_SECTORS = 72


def rule(eviction: int, read_ahead: int = 0) -> CacheRule:
    return CacheRule(
        CacheMethod.DISPLACE,
        eviction_sectors=SectorCount(eviction),
        read_ahead_sectors=SectorCount(read_ahead),
    )


def sectors(start: int, count: int) -> SectorRead:
    return SectorRead(SectorAddress(start), SectorCount(count))


def settled_history(eviction: int, read_ahead: int = 0) -> ReadHistory:
    """Return a history whose session has already evicted earlier audio."""
    history = ReadHistory(rule(eviction, read_ahead))
    history.completed(sectors(900, eviction), returned=False)
    history.interrupted()
    return history


def test_a_new_session_cannot_vouch_for_what_the_cache_holds() -> None:
    history = ReadHistory(rule(eviction=10))

    assert history.needs_clearing(sectors(0, 4))

    history.completed(sectors(100, 10), returned=False)

    assert not history.needs_clearing(sectors(0, 4))


def test_audio_that_was_never_returned_needs_no_clearing() -> None:
    history = settled_history(eviction=10)

    history.completed(sectors(0, 4), returned=True)

    assert not history.needs_clearing(sectors(4, 4))
    assert not history.needs_clearing(sectors(50, 4))


def test_a_repeated_read_needs_clearing() -> None:
    history = settled_history(eviction=10)

    history.completed(sectors(0, 4), returned=True)

    assert history.needs_clearing(sectors(0, 4))
    assert history.needs_clearing(sectors(1, 2))


def test_a_clearing_window_makes_the_repeat_a_new_read() -> None:
    history = settled_history(eviction=10)
    history.completed(sectors(20, 4), returned=True)

    history.completed(sectors(10, 5), returned=False)
    history.completed(sectors(15, 5), returned=False)

    assert not history.needs_clearing(sectors(20, 4))


def test_reading_on_through_other_audio_clears_as_a_window_does() -> None:
    history = settled_history(eviction=10)
    history.completed(sectors(0, 4), returned=True)

    history.completed(sectors(4, 4), returned=True)
    history.completed(sectors(8, 4), returned=True)
    assert history.needs_clearing(sectors(0, 4))

    history.completed(sectors(12, 4), returned=True)

    assert not history.needs_clearing(sectors(0, 4))
    # The last command's audio has had nothing read after it.
    assert history.needs_clearing(sectors(12, 4))


def test_two_short_stretches_do_not_add_up_to_an_eviction() -> None:
    history = settled_history(eviction=10)
    history.completed(sectors(0, 4), returned=True)

    history.completed(sectors(30, 6), returned=False)
    history.completed(sectors(50, 6), returned=False)

    assert history.needs_clearing(sectors(0, 4))


def test_an_interruption_ends_the_stretch_being_read() -> None:
    history = settled_history(eviction=10)
    history.completed(sectors(0, 4), returned=True)

    history.completed(sectors(30, 6), returned=False)
    history.interrupted()
    history.completed(sectors(36, 6), returned=False)

    assert history.needs_clearing(sectors(0, 4))


def test_reading_within_the_read_ahead_of_the_target_does_not_count() -> None:
    history = settled_history(eviction=10, read_ahead=3)
    history.completed(sectors(20, 4), returned=True)

    # Ten sectors, of which the last three lie within the read-ahead.
    history.completed(sectors(10, 10), returned=False)
    assert history.needs_clearing(sectors(20, 4))

    history.interrupted()
    history.completed(sectors(7, 10), returned=False)

    assert not history.needs_clearing(sectors(20, 4))


def test_a_command_that_reads_on_may_repeat_the_end_of_the_one_before() -> None:
    history = settled_history(eviction=10)

    history.completed(sectors(0, 6), returned=True)

    assert not history.needs_clearing(sectors(4, 6))
    # Starting where the last command started is a repeat, not reading on.
    assert history.needs_clearing(sectors(0, 8))


def test_the_second_reading_of_a_long_sweep_needs_no_clearing() -> None:
    history = settled_history(eviction=10)
    commands = [sectors(max(0, start - 2), 6) for start in range(0, 40, 4)]

    for command in commands:
        assert not history.needs_clearing(command)
        history.completed(command, returned=True)

    for command in commands:
        assert not history.needs_clearing(command)
        history.completed(command, returned=True)


def test_the_second_reading_of_a_short_sweep_is_cleared_once() -> None:
    history = settled_history(eviction=10)
    commands = [sectors(max(100, start - 2), 6) for start in range(100, 112, 4)]
    for command in commands:
        history.completed(command, returned=True)

    assert history.needs_clearing(commands[0])

    history.completed(sectors(90, 10), returned=False)

    for command in commands:
        assert not history.needs_clearing(command)
        history.completed(command, returned=True)


def test_a_pass_over_several_blocks_is_cleared_once() -> None:
    history = settled_history(eviction=10)
    blocks = [sectors(200, 6), sectors(220, 6), sectors(260, 6)]
    for block in blocks:
        history.completed(block, returned=True)

    # The next pass repeats all three. One window before the first block
    # stands between every block and its earlier read.
    assert history.needs_clearing(blocks[0])
    history.completed(sectors(190, 10), returned=False)

    for block in blocks:
        assert not history.needs_clearing(block)
        history.completed(block, returned=True)
    assert history.needs_clearing(blocks[0])


class LabelledBackend(CachedBackend):
    """Return, as each sector's audio, the count of its physical reads."""

    def sector(self, position: int) -> bytes:
        if position in self.cache:
            self.cache.move_to_end(position)
            return self.cache[position]

        self.physical_reads[position] += 1
        data = self.physical_reads[position].to_bytes(4, "little") * 588
        self.cache[position] = data
        while len(self.cache) > self.capacity:
            self.cache.popitem(last=False)
        return data


def labels(pcm: bytes) -> list[int]:
    return [
        int.from_bytes(pcm[offset : offset + 4], "little")
        for offset in range(0, len(pcm), SECTOR)
    ]


@pytest.mark.parametrize(
    ("capacity", "read_ahead"), [(1, 0), (3, 0), (3, 2), (8, 1), (12, 4)]
)
def test_no_fresh_read_returns_audio_the_session_returned_before(
    capacity: int, read_ahead: int
) -> None:
    backend = LabelledBackend(capacity=capacity, read_ahead=read_ahead)
    token = CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, token)
    drive = drive.with_cache_rule(backend.cache_rule())
    choose = random.Random(capacity * 100 + read_ahead)
    returned: dict[int, set[int]] = {}
    previous: tuple[int, int] | None = None
    cleared = 0

    with drive.open(drive.layout.media_id) as session:
        for _ in range(600):
            count = choose.randint(1, 8)
            if previous is not None and choose.random() < 0.6:
                # Read on from the last command, repeating up to two sectors.
                start = min(previous[1] - choose.randint(0, 2), DISC_SECTORS - count)
            else:
                start = choose.randint(0, DISC_SECTORS - count)
            commands_before = len(backend.log)

            try:
                block = session.read(
                    SectorAddress(start), SectorCount(count), token, bypass_cache=True
                )
            except DeviceError:
                # No room for a clearing window around this target.
                previous = None
                continue

            assert block.fresh
            clearing = len(backend.log) - commands_before - 1
            cleared += bool(clearing)
            repeated_until = start
            if (
                not clearing
                and previous is not None
                and previous[0] < start <= previous[1] < start + count
            ):
                repeated_until = previous[1]

            for sector, label in zip(
                range(start, start + count), labels(block.pcm), strict=True
            ):
                seen = returned.setdefault(sector, set())
                if sector >= repeated_until:
                    assert label not in seen, (sector, start, count)
                seen.add(label)
            previous = (start, start + count)

    # The reads themselves did part of the clearing.
    assert 0 < cleared < 600


def test_a_sweep_read_twice_is_cleared_only_when_the_session_starts() -> None:
    backend = LabelledBackend(capacity=3, read_ahead=1)
    token = CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, token)
    drive = drive.with_cache_rule(backend.cache_rule())
    sweep = drive.info.fresh_sweep_sectors
    commands = [(max(0, start - 2), start + 4) for start in range(0, sweep, 4)]
    readings = []

    with drive.open(drive.layout.media_id) as session:
        for _ in range(2):
            reading = []
            for first, end in commands:
                block = session.read(
                    SectorAddress(first),
                    SectorCount(end - first),
                    token,
                    bypass_cache=True,
                )
                assert block.fresh
                reading.append(labels(block.pcm)[-4:])
            readings.append(reading)

    assert sweep == 2 * (3 + 1) + 3 * 8
    # Every sector of every block came from a different physical read.
    assert all(
        label != repeated
        for first, second in zip(*readings, strict=True)
        for label, repeated in zip(first, second, strict=True)
    )
    # One clearing window of three sectors, then nothing but the two sweeps.
    assert len(backend.log) == 1 + 2 * len(commands)


def test_a_sweep_of_commands_with_guard_sectors_needs_no_more_clearing() -> None:
    backend = LabelledBackend(capacity=3, read_ahead=1)
    token = CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, token)
    drive = drive.with_cache_rule(backend.cache_rule())
    sweep = drive.info.fresh_sweep_sectors
    # Aligned reading: each command of a one-sector block also reads the two
    # sectors delivered before it and two guard sectors at either end.
    commands = [(start - 4, start + 3) for start in range(4, 4 + sweep)]
    readings = []

    with drive.open(drive.layout.media_id) as session:
        for _ in range(2):
            reading = []
            for first, end in commands:
                block = session.read(
                    SectorAddress(first),
                    SectorCount(end - first),
                    token,
                    bypass_cache=True,
                )
                assert block.fresh
                reading.append(labels(block.pcm)[4])
            readings.append(reading)

    assert all(end - first <= drive.info.max_read_sectors for first, end in commands)
    # Every block came from a different physical read in the two readings.
    assert all(label != repeated for label, repeated in zip(*readings, strict=True))
    # One clearing window, then nothing but the two sweeps.
    assert len(backend.log) == 1 + 2 * len(commands)
