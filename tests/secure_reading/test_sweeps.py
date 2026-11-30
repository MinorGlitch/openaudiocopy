"""The ordinary reads of a drive that caches audio are made in sweeps."""

import random
from collections.abc import Callable

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import (
    CachePreparationError,
    DeviceError,
    DeviceErrorCode,
    ReadBlock,
    ReadSession,
)
from openaudiocopy.core.extraction.secure.reader import SecureReader
from openaudiocopy.core.models.disc import DiscLayout, DiscTrack
from openaudiocopy.core.models.measurements import ReadEffort
from openaudiocopy.core.models.recovery import (
    ReadObservation,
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
from openaudiocopy.devices.virtual import (
    FaultKind,
    MemoryPcm,
    ReadFault,
    VirtualDrive,
)

SECTORS = 200
FRAMES = 588
SECTOR = FRAMES * 4
AUDIO = random.Random(2026).randbytes(SECTORS * SECTOR)
AVAILABLE = SampleRange(SampleFramePosition(0), SampleFramePosition(SECTORS * FRAMES))
LOW = SecureSettings(RecoveryQuality.LOW)
LOW_C2 = SecureSettings(RecoveryQuality.LOW, use_c2=True)

# Three blocks of twenty sectors.
SWEEP = SectorCount(60)
FIRST_SWEEP = [(0, 20), (18, 22), (38, 22)]


def drive(
    faults: tuple[ReadFault, ...] = (), sweep: SectorCount = SWEEP
) -> VirtualDrive:
    layout = DiscLayout(
        "sweep-fixture",
        (DiscTrack(1, SectorAddress(0), SectorAddress(SECTORS)),),
        SectorAddress(SECTORS),
    )
    return VirtualDrive(
        layout, MemoryPcm(AUDIO), faults=faults, fresh_sweep_sectors=sweep
    )


def audio(first_sector: int, end_sector: int) -> bytes:
    return AUDIO[first_sector * SECTOR : end_sector * SECTOR]


class CommandLog:
    """Record the commands a reader issues to its session."""

    def __init__(self, session: ReadSession) -> None:
        self._session = session
        self.commands: list[tuple[int, int]] = []

    @property
    def layout(self) -> DiscLayout:
        return self._session.layout

    def read(
        self,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
        *,
        bypass_cache: bool = False,
        c2: bool = False,
    ) -> ReadBlock:
        self.commands.append((start, count))
        return self._session.read(
            start, count, cancel, bypass_cache=bypass_cache, c2=c2
        )


def test_a_sweep_reads_its_blocks_once_and_then_again() -> None:
    source = drive()

    with source.open(source.layout.media_id) as session:
        log = CommandLog(session)
        reader = SecureReader(log, source.info, AVAILABLE, LOW)
        block = reader.read(SectorAddress(0), SectorCount(60), CancellationToken())

    assert block.pcm == audio(0, 60)
    assert log.commands == FIRST_SWEEP + FIRST_SWEEP
    assert reader.report.status == RecoveryStatus.CONSISTENT
    assert reader.report.read_commands == 6


def test_a_sweep_is_a_whole_number_of_blocks() -> None:
    source = drive(sweep=SectorCount(45))
    cancel = CancellationToken()

    with source.open(source.layout.media_id) as session:
        log = CommandLog(session)
        reader = SecureReader(log, source.info, AVAILABLE, LOW, planned=AVAILABLE)
        for start in (0, 20, 40):
            reader.read(SectorAddress(start), SectorCount(20), cancel)

    assert log.commands == FIRST_SWEEP + FIRST_SWEEP


def test_a_single_c2_read_of_each_block_is_one_sweep() -> None:
    source = drive()

    with source.open(source.layout.media_id) as session:
        log = CommandLog(session)
        reader = SecureReader(log, source.info, AVAILABLE, LOW_C2)
        block = reader.read(SectorAddress(0), SectorCount(60), CancellationToken())

    assert block.pcm == audio(0, 60)
    assert log.commands == FIRST_SWEEP
    assert reader.report.status == RecoveryStatus.C2_CLEAN


def test_a_drive_that_never_caches_is_read_block_by_block() -> None:
    source = drive(sweep=SectorCount(0))

    with source.open(source.layout.media_id) as session:
        log = CommandLog(session)
        reader = SecureReader(log, source.info, AVAILABLE, LOW, planned=AVAILABLE)
        block = reader.read(SectorAddress(0), SectorCount(60), CancellationToken())

    assert block.pcm == audio(0, 60)
    assert log.commands == [(0, 20), (0, 20), (18, 22), (18, 22), (38, 22), (38, 22)]


def test_a_sweep_does_not_read_past_a_call_that_announced_nothing() -> None:
    source = drive()
    cancel = CancellationToken()

    with source.open(source.layout.media_id) as session:
        log = CommandLog(session)
        reader = SecureReader(log, source.info, AVAILABLE, LOW)
        first = reader.read(SectorAddress(0), SectorCount(20), cancel)
        second = reader.read(SectorAddress(20), SectorCount(20), cancel)

    assert first.pcm + second.pcm == audio(0, 40)
    assert log.commands == [(0, 20), (0, 20), (18, 22), (18, 22)]


def test_sweeps_read_ahead_through_the_announced_audio() -> None:
    source = drive()
    cancel = CancellationToken()
    commands_after_each_call = []
    delivered = []

    with source.open(source.layout.media_id) as session:
        log = CommandLog(session)
        reader = SecureReader(log, source.info, AVAILABLE, LOW, planned=AVAILABLE)
        for start in range(0, SECTORS, 20):
            block = reader.read(SectorAddress(start), SectorCount(20), cancel)
            delivered.append(block.pcm)
            commands_after_each_call.append(len(log.commands))

    assert b"".join(delivered) == AUDIO
    # Two sweeps of three blocks. The four blocks left are less than two
    # sweeps, so the last sweep takes them all.
    assert commands_after_each_call == [6, 6, 6, 12, 12, 12, 20, 20, 20, 20]
    assert log.commands[12:16] == [(118, 22), (138, 22), (158, 22), (178, 22)]
    assert log.commands[16:] == log.commands[12:16]


def test_a_mismatch_rereads_its_block_and_keeps_the_rest_of_the_sweep() -> None:
    # The first reading of the second block has a wrong frame in its audio.
    wrong_frame = 2 * FRAMES + 7
    faults = (ReadFault(2, FaultKind.CORRUPT, corrupt_frames=(wrong_frame,)),)
    source = drive(faults)
    efforts: list[ReadEffort] = []

    with source.open(source.layout.media_id) as session:
        log = CommandLog(session)
        reader = SecureReader(log, source.info, AVAILABLE, LOW, effort=efforts.append)
        block = reader.read(SectorAddress(0), SectorCount(60), CancellationToken())

    assert block.pcm == audio(0, 60)
    assert log.commands == FIRST_SWEEP + FIRST_SWEEP + [(18, 22)] * 16
    assert reader.report.status == RecoveryStatus.RECOVERED
    assert reader.report.reread_ranges == (
        SampleRange(SampleFramePosition(20 * FRAMES), SampleFramePosition(40 * FRAMES)),
    )
    assert [
        (effort.baseline_sectors, effort.requested_sectors) for effort in efforts
    ] == [
        (40, 40),
        (44, 18 * 22),
        (44, 44),
    ]


def test_a_block_after_unconfirmed_audio_is_delivered_without_comparison() -> None:
    # Half of the second block's reads have a wrong frame in its last sector,
    # so the third block's command repeats audio that nothing confirmed.
    last_sector_frame = 21 * FRAMES + 7
    faults = tuple(
        ReadFault(call, FaultKind.CORRUPT, corrupt_frames=(last_sector_frame,))
        for call in (2, *range(7, 23, 2))
    )
    source = drive(faults)

    with source.open(source.layout.media_id) as session:
        log = CommandLog(session)
        reader = SecureReader(log, source.info, AVAILABLE, LOW)
        block = reader.read(SectorAddress(0), SectorCount(60), CancellationToken())

    assert reader.report.status == RecoveryStatus.SUSPICIOUS
    assert block.pcm[: 20 * SECTOR] == audio(0, 20)
    assert block.pcm[40 * SECTOR :] == audio(40, 60)
    # The third block's two sweep reads agree and are not read again.
    assert len(log.commands) == 6 + 16
    assert reader.report.reread_ranges == (
        SampleRange(SampleFramePosition(20 * FRAMES), SampleFramePosition(40 * FRAMES)),
    )


def test_a_caller_that_reads_elsewhere_starts_a_new_sweep() -> None:
    source = drive()
    cancel = CancellationToken()

    with source.open(source.layout.media_id) as session:
        log = CommandLog(session)
        reader = SecureReader(log, source.info, AVAILABLE, LOW, planned=AVAILABLE)
        first = reader.read(SectorAddress(0), SectorCount(20), cancel)
        elsewhere = reader.read(SectorAddress(100), SectorCount(20), cancel)

    assert first.pcm == audio(0, 20)
    assert elsewhere.pcm == audio(100, 120)
    # The hundred sectors from there to the end are one sweep of five blocks.
    assert log.commands[6:11] == [(100, 20), (118, 22), (138, 22), (158, 22), (178, 22)]
    assert log.commands[11:] == log.commands[6:11]


MEDIUM = SecureSettings(RecoveryQuality.MEDIUM)
SECOND_BLOCK = (18, 22)
THIRD_BLOCK = (38, 22)
# After the six commands of the sweep, a round rereads the second and third
# blocks in turn: the second on odd calls, the third on even ones.
THIRD_BLOCK_REREADS = range(8, 39, 2)


def sectors(first: int, end: int) -> SampleRange:
    return SampleRange(
        SampleFramePosition(first * FRAMES), SampleFramePosition(end * FRAMES)
    )


def test_damaged_blocks_of_a_sweep_are_reread_in_turn() -> None:
    wrong_frame = 2 * FRAMES + 7
    faults = tuple(
        ReadFault(call, FaultKind.CORRUPT, corrupt_frames=(wrong_frame,))
        for call in (2, 3)
    )
    source = drive(faults)
    efforts: list[ReadEffort] = []

    with source.open(source.layout.media_id) as session:
        log = CommandLog(session)
        reader = SecureReader(log, source.info, AVAILABLE, LOW, effort=efforts.append)
        block = reader.read(SectorAddress(0), SectorCount(60), CancellationToken())

    assert block.pcm == audio(0, 60)
    # Each pass reads both blocks once, so other audio lies between two reads
    # of the same block.
    assert log.commands[6:] == [SECOND_BLOCK, THIRD_BLOCK] * 16
    assert reader.report.status == RecoveryStatus.RECOVERED
    assert reader.report.reread_ranges == (sectors(20, 60),)
    assert not reader.report.suspicious_ranges
    assert [
        (effort.baseline_sectors, effort.requested_sectors) for effort in efforts
    ] == [
        (40, 40),
        (44, 18 * 22),
        (44, 18 * 22),
    ]


def test_a_block_that_settles_takes_no_part_in_later_rounds() -> None:
    wrong_frame = 2 * FRAMES + 7
    # Half of the third block's first round disagrees about one frame.
    undecided = tuple(THIRD_BLOCK_REREADS)[::2]
    faults = tuple(
        ReadFault(call, FaultKind.CORRUPT, corrupt_frames=(wrong_frame,))
        for call in (2, 3, *undecided)
    )
    source = drive(faults)

    with source.open(source.layout.media_id) as session:
        log = CommandLog(session)
        reader = SecureReader(log, source.info, AVAILABLE, MEDIUM)
        block = reader.read(SectorAddress(0), SectorCount(60), CancellationToken())

    assert block.pcm == audio(0, 60)
    assert log.commands[6:38] == [SECOND_BLOCK, THIRD_BLOCK] * 16
    assert log.commands[38:] == [THIRD_BLOCK] * 16
    assert reader.report.status == RecoveryStatus.RECOVERED


def test_a_block_reread_ahead_is_compared_with_the_audio_before_it_when_delivered() -> (
    None
):
    wrong_frame = 2 * FRAMES + 7
    # Every reread of the third block returns audio from five sectors earlier.
    # They agree with each other, which only its repeated sectors can expose.
    faults = (
        ReadFault(2, FaultKind.CORRUPT, corrupt_frames=(wrong_frame,)),
        ReadFault(3, FaultKind.CORRUPT, corrupt_frames=(wrong_frame,)),
        *(
            ReadFault(call, FaultKind.SHIFT, shift_frames=-5 * FRAMES)
            for call in THIRD_BLOCK_REREADS
        ),
    )
    source = drive(faults)

    with source.open(source.layout.media_id) as session:
        reader = SecureReader(session, source.info, AVAILABLE, LOW)
        block = reader.read(SectorAddress(0), SectorCount(60), CancellationToken())

    assert block.pcm[: 40 * SECTOR] == audio(0, 40)
    assert reader.report.status == RecoveryStatus.SUSPICIOUS
    # Nothing shows which of the two blocks is in the wrong place.
    assert reader.report.suspicious_ranges == (sectors(20, 60),)


SECOND_BLOCK_BY_SECTOR = [(sector, 1) for sector in range(20, 40)] * 2
THIRD_BLOCK_BY_SECTOR = [(sector, 1) for sector in range(40, 60)] * 2


def test_a_block_whose_ordinary_reads_all_fail_is_read_by_sector_at_once() -> None:
    faults = tuple(ReadFault(call, FaultKind.READ_ERROR) for call in (2, 5))
    source = drive(faults)

    with source.open(source.layout.media_id) as session:
        log = CommandLog(session)
        reader = SecureReader(log, source.info, AVAILABLE, LOW)
        block = reader.read(SectorAddress(0), SectorCount(60), CancellationToken())

    # The command that failed twice is not issued a third time.
    assert log.commands[6:] == SECOND_BLOCK_BY_SECTOR
    assert block.pcm == audio(0, 60)
    assert reader.report.status == RecoveryStatus.RECOVERED
    assert reader.report.reread_ranges == (sectors(20, 40),)
    assert reader.report.read_errors == 2


def test_a_block_ahead_whose_ordinary_reads_all_failed_joins_no_round() -> None:
    wrong_frame = 2 * FRAMES + 7
    # The second block's readings differ. Both readings of the third fail.
    faults = (
        ReadFault(2, FaultKind.CORRUPT, corrupt_frames=(wrong_frame,)),
        *(ReadFault(call, FaultKind.READ_ERROR) for call in (3, 6)),
    )
    source = drive(faults)

    with source.open(source.layout.media_id) as session:
        log = CommandLog(session)
        reader = SecureReader(log, source.info, AVAILABLE, LOW)
        block = reader.read(SectorAddress(0), SectorCount(60), CancellationToken())

    # The round rereads the second block alone. The third is read by sector
    # when its turn comes.
    rereads = log.commands[6:]
    assert rereads[:16] == [SECOND_BLOCK] * 16
    assert rereads[16:] == THIRD_BLOCK_BY_SECTOR
    assert block.pcm == audio(0, 60)
    assert reader.report.status == RecoveryStatus.RECOVERED
    assert reader.report.reread_ranges == (sectors(20, 60),)
    assert reader.report.read_errors == 2


def test_a_block_whose_rereads_keep_failing_leaves_the_round_after_three() -> None:
    # One ordinary read of the second block fails and the other succeeds, so
    # the block is reread. Its first rereads fail.
    faults = tuple(ReadFault(call, FaultKind.READ_ERROR) for call in (2, 7, 8, 9))
    source = drive(faults)

    with source.open(source.layout.media_id) as session:
        log = CommandLog(session)
        reader = SecureReader(log, source.info, AVAILABLE, LOW)
        block = reader.read(SectorAddress(0), SectorCount(60), CancellationToken())

    # Three failed rereads end the round. The block is then read by sector,
    # which works here.
    assert log.commands[6:9] == [SECOND_BLOCK] * 3
    assert log.commands[9:] == SECOND_BLOCK_BY_SECTOR
    assert block.pcm == audio(0, 60)
    assert reader.report.status == RecoveryStatus.RECOVERED
    assert reader.report.read_errors == 1 + 3


def test_each_round_tries_an_unreadable_block_again() -> None:
    # One ordinary read of the second block fails, and every reread.
    faults = tuple(ReadFault(call, FaultKind.READ_ERROR) for call in (2, *range(7, 16)))
    source = drive(faults)

    with source.open(source.layout.media_id) as session:
        log = CommandLog(session)
        reader = SecureReader(log, source.info, AVAILABLE, MEDIUM)
        reader.read(SectorAddress(0), SectorCount(60), CancellationToken())

    # Three rounds of three failed reads each, before it is read by sector.
    assert log.commands[6:15] == [SECOND_BLOCK] * 9
    assert log.commands[15:] == SECOND_BLOCK_BY_SECTOR
    assert reader.report.read_errors == 1 + 3 * 3


def test_a_read_that_succeeds_keeps_the_block_in_the_round() -> None:
    # One ordinary read of the second block fails, so it is reread. Two
    # failures, then reads that work: the block is not given up.
    faults = tuple(ReadFault(call, FaultKind.READ_ERROR) for call in (2, 7, 8))
    source = drive(faults)

    with source.open(source.layout.media_id) as session:
        log = CommandLog(session)
        reader = SecureReader(log, source.info, AVAILABLE, LOW)
        block = reader.read(SectorAddress(0), SectorCount(60), CancellationToken())

    assert log.commands[6:] == [SECOND_BLOCK] * 16
    assert block.pcm == audio(0, 60)
    assert reader.report.status == RecoveryStatus.RECOVERED


def test_an_unreadable_block_does_not_hold_up_the_blocks_reread_with_it() -> None:
    wrong_frame = 2 * FRAMES + 7
    # One ordinary read of the second block fails, and its first three
    # rereads. The third block's readings differ.
    faults = (
        *(ReadFault(call, FaultKind.READ_ERROR) for call in (2, 7, 9, 11)),
        ReadFault(3, FaultKind.CORRUPT, corrupt_frames=(wrong_frame,)),
    )
    source = drive(faults)

    with source.open(source.layout.media_id) as session:
        log = CommandLog(session)
        reader = SecureReader(log, source.info, AVAILABLE, LOW)
        block = reader.read(SectorAddress(0), SectorCount(60), CancellationToken())

    rereads = log.commands[6:]
    assert rereads[:6] == [SECOND_BLOCK, THIRD_BLOCK] * 3
    assert rereads[6:19] == [THIRD_BLOCK] * 13
    assert rereads[19:] == SECOND_BLOCK_BY_SECTOR
    assert block.pcm == audio(0, 60)
    assert not reader.report.suspicious_ranges


class UnreadableSectors(CommandLog):
    """Fail every command that covers one of the given sectors."""

    def __init__(self, session: ReadSession, *unreadable: int) -> None:
        super().__init__(session)
        self._unreadable = unreadable

    def read(
        self,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
        *,
        bypass_cache: bool = False,
        c2: bool = False,
    ) -> ReadBlock:
        self.commands.append((start, count))
        if any(start <= sector < start + count for sector in self._unreadable):
            raise DeviceError(DeviceErrorCode.READ_FAILED, "Unreadable sector")
        return self._session.read(
            start, count, cancel, bypass_cache=bypass_cache, c2=c2
        )


def test_only_the_sectors_the_drive_cannot_read_are_lost() -> None:
    source = drive()

    with source.open(source.layout.media_id) as session:
        log = UnreadableSectors(session, 25)
        reader = SecureReader(log, source.info, AVAILABLE, LOW)
        block = reader.read(SectorAddress(0), SectorCount(60), CancellationToken())

    # Both ordinary reads of the second block fail, so it is not reread but
    # read sector by sector.
    assert block.pcm[: 25 * SECTOR] == audio(0, 25)
    assert block.pcm[25 * SECTOR : 26 * SECTOR] == bytes(SECTOR)
    assert block.pcm[26 * SECTOR :] == audio(26, 60)
    assert reader.report.status == RecoveryStatus.SUSPICIOUS
    assert reader.report.suspicious_ranges == (sectors(25, 26),)
    assert reader.report.reread_ranges == (sectors(20, 40),)

    by_sector = log.commands[6:]
    singles = [(sector, 1) for sector in range(20, 40)]
    assert by_sector[:40] == singles + singles
    # The unreadable sector is then reread like a block, and given up.
    assert by_sector[40:] == [(25, 1)] * 3
    assert reader.report.read_errors == 2 + 2 + 3


def test_two_unreadable_sectors_of_a_block_are_reread_in_turn() -> None:
    source = drive()

    with source.open(source.layout.media_id) as session:
        log = UnreadableSectors(session, 25, 31)
        reader = SecureReader(log, source.info, AVAILABLE, LOW)
        block = reader.read(SectorAddress(0), SectorCount(60), CancellationToken())

    assert block.pcm[26 * SECTOR : 31 * SECTOR] == audio(26, 31)
    assert reader.report.suspicious_ranges == (sectors(25, 26), sectors(31, 32))
    assert log.commands[-6:] == [(25, 1), (31, 1)] * 3


def test_the_block_after_a_split_one_is_compared_with_its_confirmed_end() -> None:
    source = drive()

    with source.open(source.layout.media_id) as session:
        log = UnreadableSectors(session, 39)
        reader = SecureReader(log, source.info, AVAILABLE, LOW)
        block = reader.read(SectorAddress(0), SectorCount(60), CancellationToken())

    # The third block's command repeats sectors 38 and 39, so it fails too
    # and is split; nothing confirmed precedes sector 40.
    assert block.pcm[: 39 * SECTOR] == audio(0, 39)
    assert block.pcm[40 * SECTOR :] == audio(40, 60)
    assert reader.report.suspicious_ranges == (sectors(39, 40),)


def test_sector_reading_gives_up_after_three_unreadable_sectors_in_a_row() -> None:
    source = drive()

    with source.open(source.layout.media_id) as session:
        log = UnreadableSectors(session, *range(24, 60))
        reader = SecureReader(log, source.info, AVAILABLE, LOW)
        block = reader.read(SectorAddress(0), SectorCount(40), CancellationToken())

    # Sectors 20 to 23 are read, twice each. The third failure in a row, at
    # sector 26, ends the attempt: nothing from sector 24 on is read again.
    by_sector = log.commands[4:]
    assert by_sector == [(sector, 1) for sector in (20, 21, 22, 23, 24, 25, 26)] + [
        (sector, 1) for sector in (20, 21, 22, 23)
    ]
    assert block.pcm[: 24 * SECTOR] == audio(0, 24)
    assert block.pcm[24 * SECTOR :] == bytes(16 * SECTOR)
    assert reader.report.suspicious_ranges == (sectors(24, 40),)
    assert reader.report.read_errors == 2 + 3


def test_two_unreadable_sectors_in_a_row_do_not_end_sector_reading() -> None:
    source = drive()

    with source.open(source.layout.media_id) as session:
        log = UnreadableSectors(session, 24, 25)
        reader = SecureReader(log, source.info, AVAILABLE, LOW)
        block = reader.read(SectorAddress(0), SectorCount(40), CancellationToken())

    assert block.pcm[26 * SECTOR :] == audio(26, 40)
    assert reader.report.suspicious_ranges == (sectors(24, 26),)


def observed(
    observations: list[ReadObservation], source: SampleRange
) -> list[tuple[int, int, int, int, bool]]:
    """Commands, rounds, failed commands, open frames and settled, for one range."""
    return [
        (
            value.attempt,
            value.rounds,
            value.read_errors,
            value.open_frames,
            value.settled,
        )
        for value in observations
        if value.source == source
    ]


def record(observations: list[ReadObservation]) -> Callable[[ReadObservation], bool]:
    """Collect observations; the drive speed is never changed."""

    def observe(value: ReadObservation) -> bool:
        observations.append(value)
        return False

    return observe


def test_a_block_reread_ahead_reports_the_rounds_it_was_given() -> None:
    wrong_frame = 2 * FRAMES + 7
    faults = tuple(
        ReadFault(call, FaultKind.CORRUPT, corrupt_frames=(wrong_frame,))
        for call in (2, 3)
    )
    source = drive(faults)
    observations: list[ReadObservation] = []

    with source.open(source.layout.media_id) as session:
        reader = SecureReader(
            session, source.info, AVAILABLE, LOW, observe=record(observations)
        )
        reader.read(SectorAddress(0), SectorCount(60), CancellationToken())

    # The second block's round settled the third block too. Its ordinary
    # reads are not reported as if it were still to be reread.
    assert observed(observations, sectors(20, 40)) == [
        (2, 0, 0, 20 * FRAMES, False),
        (18, 1, 0, 0, True),
    ]
    assert observed(observations, sectors(40, 60)) == [(18, 1, 0, 0, True)]


def test_a_block_reread_ahead_and_still_open_reports_that_round_first() -> None:
    wrong_frame = 2 * FRAMES + 7
    # Half of the third block's first round disagrees about one frame.
    undecided = tuple(THIRD_BLOCK_REREADS)[::2]
    faults = tuple(
        ReadFault(call, FaultKind.CORRUPT, corrupt_frames=(wrong_frame,))
        for call in (2, 3, *undecided)
    )
    source = drive(faults)
    observations: list[ReadObservation] = []

    with source.open(source.layout.media_id) as session:
        reader = SecureReader(
            session, source.info, AVAILABLE, MEDIUM, observe=record(observations)
        )
        reader.read(SectorAddress(0), SectorCount(60), CancellationToken())

    # The round made ahead left one frame open, so the block is about to be
    # reread, and the next round settles it.
    assert observed(observations, sectors(40, 60)) == [
        (18, 1, 0, 1, False),
        (34, 2, 0, 0, True),
    ]


def test_a_block_read_by_sector_reports_its_outcome_when_finished() -> None:
    source = drive()
    observations: list[ReadObservation] = []

    with source.open(source.layout.media_id) as session:
        log = UnreadableSectors(session, 25)
        reader = SecureReader(
            log, source.info, AVAILABLE, LOW, observe=record(observations)
        )
        reader.read(SectorAddress(0), SectorCount(60), CancellationToken())

    # The block's two failed commands, its forty sector reads and the three
    # failed rereads of sector 25, which is left open.
    assert observed(observations, sectors(20, 40)) == [
        (2, 0, 2, 20 * FRAMES, False),
        (2 + 40 + 3, 0, 2 + 2 + 3, FRAMES, True),
    ]
    assert observed(observations, sectors(25, 26)) == [
        (2, 0, 2, FRAMES, False),
        (2 + 3, 1, 2 + 3, FRAMES, True),
    ]


def test_sectors_given_up_are_reported_open_with_their_block() -> None:
    source = drive()
    observations: list[ReadObservation] = []

    with source.open(source.layout.media_id) as session:
        log = UnreadableSectors(session, *range(24, 60))
        reader = SecureReader(
            log, source.info, AVAILABLE, LOW, observe=record(observations)
        )
        reader.read(SectorAddress(0), SectorCount(40), CancellationToken())

    # Seven sectors read once and four of them again; the last three failed.
    assert observed(observations, sectors(20, 40)) == [
        (2, 0, 2, 20 * FRAMES, False),
        (2 + 11, 0, 2 + 3, 16 * FRAMES, True),
    ]


class ObservationLog:
    """Note each observation and the commands issued before it.

    The drive speed changes at the observations named by `slows_down`.
    """

    def __init__(
        self,
        log: CommandLog,
        slows_down: Callable[[ReadObservation], bool] = lambda value: False,
    ) -> None:
        self._log = log
        self._slows_down = slows_down
        self.observations: list[ReadObservation] = []
        self.commands_before: list[int] = []

    def observe(self, value: ReadObservation) -> bool:
        self.observations.append(value)
        self.commands_before.append(len(self._log.commands))
        return self._slows_down(value)

    def sweeps(self) -> list[tuple[int, ReadObservation]]:
        return [
            (commands, value)
            for commands, value in zip(
                self.commands_before, self.observations, strict=True
            )
            if value.sweep
        ]


def read_observed(
    faults: tuple[ReadFault, ...] = (),
    *,
    count: int = 60,
    slows_down: Callable[[ReadObservation], bool] = lambda value: False,
    session_type: type[CommandLog] = CommandLog,
) -> ObservationLog:
    source = drive(faults)

    with source.open(source.layout.media_id) as session:
        log = session_type(session)
        observed = ObservationLog(log, slows_down)
        reader = SecureReader(
            log,
            source.info,
            AVAILABLE,
            LOW,
            observe=observed.observe,
            planned=AVAILABLE,
        )
        for start in range(0, count, 20):
            reader.read(SectorAddress(start), SectorCount(20), CancellationToken())

    return observed


def test_two_failed_commands_in_a_sweep_are_reported_before_it_goes_on() -> None:
    # The first readings of the first two blocks fail.
    observed = read_observed(
        tuple(ReadFault(call, FaultKind.READ_ERROR) for call in (1, 2)),
        slows_down=lambda value: value.sweep and not value.settled,
    )

    # Reported after the second command, then once more when the sweep has
    # been read: no command at the lower rate failed.
    (failing_at, failing), (end_at, end) = observed.sweeps()
    assert failing_at == 2
    assert failing.source == sectors(0, 60)
    assert (failing.attempt, failing.read_errors, failing.settled) == (2, 2, False)
    assert failing.open_frames == 40 * FRAMES
    assert end_at == 6
    assert end.source == sectors(0, 60)
    assert (end.attempt, end.read_errors, end.settled) == (6, 2, True)
    assert end.open_frames == 0
    assert end.at_current_speed


def test_one_failed_command_in_a_sweep_is_not_reported_on_its_own() -> None:
    observed = read_observed((ReadFault(1, FaultKind.READ_ERROR),))

    assert observed.sweeps() == []


def test_failed_commands_are_counted_afresh_in_each_sweep() -> None:
    # The last command of the first sweep fails. Its block's round takes the
    # next sixteen, and then the first command of the second sweep fails.
    observed = read_observed(
        tuple(ReadFault(call, FaultKind.READ_ERROR) for call in (6, 6 + 16 + 1)),
        count=120,
    )

    assert observed.sweeps() == []


def test_a_sweep_that_has_no_commands_left_is_not_reported() -> None:
    # The second failure is the sweep's last command; nothing is left to
    # read more slowly.
    observed = read_observed(
        tuple(ReadFault(call, FaultKind.READ_ERROR) for call in (3, 6))
    )

    assert observed.sweeps() == []


class UnclearableCache(CommandLog):
    """The cache cannot be cleared before the first two commands."""

    def read(
        self,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
        *,
        bypass_cache: bool = False,
        c2: bool = False,
    ) -> ReadBlock:
        self.commands.append((start, count))
        if len(self.commands) <= 2:
            cause = DeviceError(DeviceErrorCode.READ_FAILED, "Clearing read failed")
            raise CachePreparationError(cause, SectorAddress(150), SectorCount(20))
        return self._session.read(
            start, count, cancel, bypass_cache=bypass_cache, c2=c2
        )


def test_failed_cache_clearing_is_not_a_failed_command() -> None:
    observed = read_observed(session_type=UnclearableCache)

    assert observed.sweeps() == []


def test_reads_made_before_a_speed_change_are_reported_as_such() -> None:
    wrong_frame = 2 * FRAMES + 7
    # The second block's readings differ; both readings of the third fail.
    faults = (
        ReadFault(2, FaultKind.CORRUPT, corrupt_frames=(wrong_frame,)),
        *(ReadFault(call, FaultKind.READ_ERROR) for call in (3, 6)),
    )
    observed = read_observed(
        faults, slows_down=lambda value: value.source == sectors(20, 40)
    )

    # The speed changes when the second block is about to be reread. The
    # third block's ordinary reads were made before that; its sectors after.
    assert [
        (value.source, value.at_current_speed) for value in observed.observations
    ] == [
        (sectors(0, 20), True),
        (sectors(20, 40), True),
        (sectors(20, 40), True),
        (sectors(40, 60), False),
        (sectors(40, 60), True),
    ]
