"""Secure reading on a scripted drive whose commands begin away from their address."""

import random
from dataclasses import replace

import pytest
from support.builders import disc_layout
from support.drives import CommandLog

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import (
    DeviceError,
    DeviceErrorCode,
)
from openaudiocopy.core.extraction.secure.reader import DeliveredTail, SecureReader
from openaudiocopy.core.models.measurements import ReadEffort
from openaudiocopy.core.models.recovery import (
    PositionSource,
    RecoveryQuality,
    RecoveryStatus,
    SecureSettings,
    StartSynchronisation,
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

SECTORS = 160
FRAMES = 588
SECTOR = FRAMES * 4
# A shifted command returns audio from beyond the track at either end.
MARGIN_SECTORS = 4
DISC = random.Random(2460).randbytes((SECTORS + 2 * MARGIN_SECTORS) * SECTOR)
AVAILABLE = SampleRange(SampleFramePosition(0), SampleFramePosition(SECTORS * FRAMES))
ALIGNED = SecureSettings(RecoveryQuality.LOW, align_reads=True)

# Stereo frames from a command's address to where its audio begins, for
# successive commands. Sixteen in a row add up to zero, so a position taken
# from their mean is the address itself.
START_SHIFTS = (0, 23, -17, 5, -31, 12, 40, -8, -26, 19, -3, 33, -38, 9, -14, -4)
SCRIPTED_COMMANDS = 400

# A read that takes a position: its block of twenty sectors from sector 10,
# two sectors before it and three after.
POSITION_COMMAND = (8, 25)
POSITION_COMMANDS = [POSITION_COMMAND] * 17
# The trial reads follow the first command.
TRIAL_OFFSETS = tuple(
    START_SHIFTS[call % 16] - START_SHIFTS[1] for call in range(2, 18)
)


def shift(call: int) -> int:
    return START_SHIFTS[call % len(START_SHIFTS)]


def drive(
    faults: tuple[ReadFault, ...] = (),
    *,
    audio: bytes = DISC,
    sweep: int = 0,
) -> VirtualDrive:
    """Return a drive that begins every command some frames from its address.

    `faults` replace the scripted shift of their commands.
    """
    scripted = {
        call: ReadFault(call, FaultKind.SHIFT, shift_frames=shift(call))
        for call in range(1, SCRIPTED_COMMANDS)
    }
    scripted.update({fault.call: fault for fault in faults})
    layout = disc_layout("aligned-reading-fixture", 0, SECTORS)
    return VirtualDrive(
        layout,
        MemoryPcm(audio, origin=SampleFramePosition(-MARGIN_SECTORS * FRAMES)),
        faults=tuple(scripted.values()),
        fresh_sweep_sectors=SectorCount(sweep),
    )


def audio(first_sector: int, end_sector: int, source: bytes = DISC) -> bytes:
    first = (first_sector + MARGIN_SECTORS) * SECTOR
    return source[first : (end_sector + MARGIN_SECTORS) * SECTOR]


def silent_until(frame: int) -> bytes:
    """Return the disc's audio with silence before one of its frames."""
    silent = (MARGIN_SECTORS * FRAMES + frame) * 4
    return bytes(silent) + DISC[silent:]


def frames(first_sector: int, end_sector: int) -> SampleRange:
    return SampleRange(
        SampleFramePosition(first_sector * FRAMES),
        SampleFramePosition(end_sector * FRAMES),
    )


def read(
    source: VirtualDrive,
    start: int,
    count: int,
    *,
    earlier: tuple[DeliveredTail, ...] = (),
) -> tuple[bytes, SecureReader, list[tuple[int, int]]]:
    with source.open(source.layout.media_id) as session:
        log = CommandLog(session)
        reader = SecureReader(log, source.info, AVAILABLE, ALIGNED, earlier=earlier)
        block = reader.read(
            SectorAddress(start), SectorCount(count), CancellationToken()
        )

    return block.pcm, reader, log.commands


def test_shifted_commands_deliver_the_audio_at_their_addresses() -> None:
    pcm, reader, commands = read(drive(), 10, 60)

    assert pcm == audio(10, 70)
    assert reader.report.status == RecoveryStatus.CONSISTENT
    assert not reader.report.reread_ranges
    # The first block takes a position, then is read twice. Every later
    # command also reads the two sectors before its block, and two guard
    # sectors at either end.
    assert commands == (
        POSITION_COMMANDS + [(8, 24)] * 2 + [(26, 26)] * 2 + [(46, 26)] * 2
    )
    assert reader.report.read_commands == len(commands)

    alignment = reader.report.alignment
    assert alignment is not None
    # The six commands after the position was taken.
    assert alignment.shifted_reads == 6
    assert alignment.minimum_shift_frames == min(shift(call) for call in range(18, 24))
    assert alignment.maximum_shift_frames == max(shift(call) for call in range(18, 24))
    assert alignment.unmatched_reads == 0
    assert alignment.incomplete_reads == 0
    assert not reader.report.out_of_step_ranges
    # The audio begins with the block, so the trials are compared by the
    # sectors from the second one read on.
    assert alignment.synchronisations == (
        StartSynchronisation(
            sector=9,
            trial_offsets=TRIAL_OFFSETS,
            offset_frames=-shift(1),
        ),
    )


def test_the_position_is_the_mean_of_where_the_trial_reads_began() -> None:
    late = tuple(
        ReadFault(call, FaultKind.SHIFT, shift_frames=10)
        for call in range(1, SCRIPTED_COMMANDS)
    )

    pcm, reader, _ = read(drive(late), 10, 20)

    # A drive that is always ten frames late cannot be told from a drive
    # with accurate stream: its reads agree, ten frames from their address.
    first = (10 + MARGIN_SECTORS) * SECTOR + 10 * 4
    assert pcm == DISC[first : first + 20 * SECTOR]
    assert reader.report.status == RecoveryStatus.CONSISTENT

    alignment = reader.report.alignment
    assert alignment is not None
    assert alignment.shifted_reads == 0
    assert alignment.synchronisations == (
        StartSynchronisation(sector=9, trial_offsets=(0,) * 16, offset_frames=0),
    )


def test_a_position_is_taken_where_audio_begins_after_silence() -> None:
    # The audio begins 100 frames into sector 30: one sector past the first
    # block, where a command of that block that began late would return it.
    onset = 30 * FRAMES + 100
    source = silent_until(onset)

    pcm, reader, commands = read(drive(audio=source), 10, 40)

    assert pcm == audio(10, 50, source)
    assert pcm[: 20 * SECTOR] == bytes(20 * SECTOR)
    assert reader.report.status == RecoveryStatus.CONSISTENT
    # Both blocks take a position: the silence the first one ends with shows
    # the second one nothing. The first block's own commands keep the third
    # sector after it, which holds the audio they are aligned by.
    assert commands == [(8, 25)] * 19 + [(26, 27)] * 17 + [(26, 26)] * 2

    alignment = reader.report.alignment
    assert alignment is not None
    assert [item.sector for item in alignment.synchronisations] == [31, 31]
    assert alignment.unmatched_reads == 0


def test_silence_is_compared_as_it_is_read() -> None:
    source = silent_until(100 * FRAMES)

    pcm, reader, commands = read(drive(audio=source), 10, 40)

    assert pcm == bytes(40 * SECTOR)
    assert reader.report.status == RecoveryStatus.CONSISTENT
    # Each block is read twice. Its first read looks beyond it for audio
    # that would need a position; nothing is aligned and no trial is read.
    assert commands == [(8, 25), (10, 20), (26, 27), (28, 22)]

    alignment = reader.report.alignment
    assert alignment is not None
    assert not alignment.synchronisations
    assert alignment.shifted_reads == 0


def test_a_command_that_holds_the_known_audio_nowhere_is_repeated() -> None:
    # The first read of the block begins 700 frames late: farther than the
    # known audio is looked for, and no whole number of sectors.
    astray = ReadFault(18, FaultKind.SHIFT, shift_frames=700)

    pcm, reader, commands = read(drive((astray,)), 10, 20)

    assert pcm == audio(10, 30)
    assert reader.report.status == RecoveryStatus.CONSISTENT
    assert commands == POSITION_COMMANDS + [(8, 24)] * 3

    alignment = reader.report.alignment
    assert alignment is not None
    assert alignment.unmatched_reads == 1
    assert alignment.shifted_reads == 2


def measured_effort(
    source: VirtualDrive, start: int, count: int
) -> list[tuple[int, int]]:
    """Return each block's planned and requested sectors."""
    efforts: list[ReadEffort] = []
    with source.open(source.layout.media_id) as session:
        reader = SecureReader(
            session, source.info, AVAILABLE, ALIGNED, effort=efforts.append
        )
        reader.read(SectorAddress(start), SectorCount(count), CancellationToken())

    return [(effort.baseline_sectors, effort.requested_sectors) for effort in efforts]


def test_taking_a_position_is_not_measured_as_extra_work() -> None:
    # The first block's seventeen position commands are left out. Its two
    # ordinary reads ask for 24 sectors each, the later blocks' for 26.
    assert measured_effort(drive(), 10, 60) == [(48, 48), (52, 52), (52, 52)]


def test_a_repeated_command_is_measured_as_extra_work() -> None:
    astray = ReadFault(18, FaultKind.SHIFT, shift_frames=700)

    assert measured_effort(drive((astray,)), 10, 20) == [(48, 3 * 24)]


def test_a_command_a_whole_sector_from_its_address_is_aligned() -> None:
    late = ReadFault(18, FaultKind.SHIFT, shift_frames=FRAMES)

    pcm, reader, commands = read(drive((late,)), 10, 20)

    assert pcm == audio(10, 30)
    assert commands == POSITION_COMMANDS + [(8, 24)] * 2

    alignment = reader.report.alignment
    assert alignment is not None
    assert alignment.unmatched_reads == 0
    assert alignment.maximum_shift_frames == FRAMES


def test_rereads_are_aligned_before_they_vote() -> None:
    # One read of the second block returns a wrong frame in sector 40.
    wrong = ReadFault(
        20,
        FaultKind.CORRUPT,
        shift_frames=shift(20),
        corrupt_frames=(40 * FRAMES + 7,),
        disc_relative=True,
    )

    pcm, reader, commands = read(drive((wrong,)), 10, 40)

    assert pcm == audio(10, 50)
    report = reader.report
    assert report.status == RecoveryStatus.RECOVERED
    assert report.reread_ranges == (frames(30, 50),)
    assert not report.suspicious_ranges
    # Sixteen rereads of the block's own command, guard sectors included.
    assert commands == POSITION_COMMANDS + [(8, 24)] * 2 + [(26, 26)] * 18
    # A read that only began some frames off is not a displaced read.
    assert not report.displaced_reads

    assert report.alignment is not None
    assert report.alignment.unmatched_reads == 0
    # Of the twenty commands after the position, one began at its address.
    assert report.alignment.shifted_reads == sum(
        shift(call) != 0 for call in range(18, 38)
    )


def test_a_block_that_cannot_be_read_is_not_split_into_sectors() -> None:
    # Both ordinary reads of the second block fail, and its first three
    # rereads, after which it leaves the round.
    failed = tuple(ReadFault(call, FaultKind.READ_ERROR) for call in range(20, 25))

    pcm, reader, commands = read(drive(failed), 10, 60)

    assert pcm[: 20 * SECTOR] == audio(10, 30)
    assert pcm[20 * SECTOR : 40 * SECTOR] == bytes(20 * SECTOR)
    assert pcm[40 * SECTOR :] == audio(50, 70)

    report = reader.report
    assert report.status == RecoveryStatus.SUSPICIOUS
    assert report.suspicious_ranges == (frames(30, 50),)
    assert report.read_errors == 5
    # No command reads a sector on its own. The third block follows silence
    # that shows it no position, so it takes one of its own.
    assert commands == (
        POSITION_COMMANDS
        + [(8, 24)] * 2
        + [(26, 26)] * 5
        + [(46, 27)] * 17
        + [(46, 26)] * 2
    )


def test_blocks_out_of_step_are_reported_with_their_alignment() -> None:
    # Every command of the second block returns audio from 3,000 frames on:
    # two ordinary reads of three commands each, and sixteen rereads.
    lost = tuple(
        ReadFault(call, FaultKind.SHIFT, shift_frames=3_000 + shift(call))
        for call in range(20, 42)
    )

    _, reader, commands = read(drive(lost), 10, 40)

    report = reader.report
    assert report.status == RecoveryStatus.SUSPICIOUS
    assert commands == POSITION_COMMANDS + [(8, 24)] * 2 + [(26, 26)] * 22
    # Nothing shows which of the two blocks the drive read from elsewhere.
    assert report.suspicious_ranges == (frames(10, 50),)

    assert report.alignment is not None
    assert report.alignment.unmatched_reads == 22
    assert report.out_of_step_ranges == (frames(10, 50),)


def test_a_sweep_aligns_each_reading_to_its_own_reads() -> None:
    pcm, reader, commands = read(drive(sweep=60), 10, 60)

    assert pcm == audio(10, 70)
    assert reader.report.status == RecoveryStatus.CONSISTENT
    # Three blocks are read from first to last, then again. The position
    # taken with the first reading serves the second one as well.
    reading = [(8, 24), (26, 26), (46, 26)]
    assert commands == POSITION_COMMANDS + reading + reading

    assert reader.report.alignment is not None
    assert reader.report.alignment.shifted_reads == 6
    assert len(reader.report.alignment.synchronisations) == 1


def test_blocks_reread_together_are_each_aligned_to_the_block_before() -> None:
    # The first reading of the sweep returns a wrong frame in its second
    # block and another in its third.
    wrong = tuple(
        ReadFault(
            call,
            FaultKind.CORRUPT,
            shift_frames=shift(call),
            corrupt_frames=(sector * FRAMES + 7,),
            disc_relative=True,
        )
        for call, sector in ((19, 35), (20, 55))
    )

    pcm, reader, commands = read(drive(wrong, sweep=60), 10, 60)

    assert pcm == audio(10, 70)
    report = reader.report
    assert report.status == RecoveryStatus.RECOVERED
    assert report.reread_ranges == (frames(30, 70),)
    assert not report.suspicious_ranges
    assert not report.displaced_reads
    # Each of the sixteen passes of the round rereads both blocks in turn.
    reading = [(8, 24), (26, 26), (46, 26)]
    assert commands == POSITION_COMMANDS + reading * 2 + [(26, 26), (46, 26)] * 16

    assert report.alignment is not None
    assert report.alignment.unmatched_reads == 0


def test_a_later_pass_goes_on_from_the_audio_delivered_before_it() -> None:
    _, first, _ = read(drive(), 10, 40)
    tail = first.delivered_tail

    assert tail is not None
    assert tail == DeliveredTail(
        end=SectorAddress(50), pcm=audio(47, 50), confirmed=True
    )

    pcm, reader, commands = read(drive(), 50, 20, earlier=(tail,))

    assert pcm == audio(50, 70)
    assert reader.report.status == RecoveryStatus.CONSISTENT
    # No position is taken: the block's commands are aligned to the two
    # sectors delivered before it.
    assert commands == [(46, 26)] * 2

    assert reader.report.alignment is not None
    assert reader.report.alignment.synchronisations == (
        StartSynchronisation(sector=50, source=PositionSource.EARLIER_AUDIO),
    )


def test_a_pass_that_begins_a_sector_before_the_last_one_ended_goes_on_too() -> None:
    _, first, _ = read(drive(), 10, 40)
    tail = first.delivered_tail
    assert tail is not None

    pcm, reader, commands = read(drive(), 49, 20, earlier=(tail,))

    assert pcm == audio(49, 69)
    assert reader.report.status == RecoveryStatus.CONSISTENT
    assert commands == [(45, 26)] * 2


def test_a_pass_that_begins_elsewhere_takes_its_own_position() -> None:
    _, first, _ = read(drive(), 10, 40)
    tail = first.delivered_tail
    assert tail is not None

    pcm, reader, commands = read(drive(), 60, 20, earlier=(tail,))

    assert pcm == audio(60, 80)
    assert commands == [(58, 25)] * 17 + [(58, 24)] * 2

    assert reader.report.alignment is not None
    assert [item.source for item in reader.report.alignment.synchronisations] == [
        PositionSource.TRIAL_READS
    ]


def test_a_later_pass_uses_the_position_an_earlier_pass_took() -> None:
    # Commands begin up to thirty frames late in a cycle of seven, so sixteen
    # trial reads average to another position depending on where in the cycle
    # they fall.
    uneven = tuple(
        ReadFault(call, FaultKind.SHIFT, shift_frames=call % 7 * 5)
        for call in range(1, SCRIPTED_COMMANDS)
    )
    source = drive(uneven)

    with source.open(source.layout.media_id) as session:
        tested = SecureReader(session, source.info, AVAILABLE, ALIGNED)
        tested_pcm = tested.read(
            SectorAddress(10), SectorCount(20), CancellationToken()
        ).pcm
        alone = SecureReader(session, source.info, AVAILABLE, ALIGNED)
        alone_pcm = alone.read(
            SectorAddress(10), SectorCount(20), CancellationToken()
        ).pcm
        log = CommandLog(session)
        copied = SecureReader(
            log,
            source.info,
            AVAILABLE,
            ALIGNED,
            earlier_positions=tested.taken_positions,
        )
        copied_pcm = copied.read(
            SectorAddress(10), SectorCount(20), CancellationToken()
        ).pcm

    # The trials of calls 2 to 17 average fifteen frames late, those of calls
    # 21 to 36 thirteen. Each pass on its own delivers its own samples.
    assert tested_pcm == DISC[(14 * FRAMES + 15) * 4 :][: 20 * SECTOR]
    assert alone_pcm == DISC[(14 * FRAMES + 13) * 4 :][: 20 * SECTOR]
    # The pass that uses the earlier position delivers the earlier samples,
    # without trial reads.
    assert copied_pcm == tested_pcm
    assert log.commands == [(8, 24)] * 2

    (taken,) = tested.taken_positions
    assert (taken.first, taken.count) == (8, 25)
    assert copied.taken_positions == ()
    assert copied.report.alignment is not None
    assert copied.report.alignment.synchronisations == (
        replace(taken.synchronisation, source=PositionSource.EARLIER_POSITION),
    )
    assert taken.synchronisation.source == PositionSource.TRIAL_READS
    # Counted from the first read, which began five frames late.
    assert taken.synchronisation.offset_frames == 10


def test_the_last_block_is_read_as_far_as_the_audio_goes() -> None:
    pcm, reader, commands = read(drive(), 140, 20)

    assert pcm == audio(140, 160)
    assert reader.report.status == RecoveryStatus.CONSISTENT
    # No sector can be read after the block. A command that began early
    # lacks the block's last frames and is issued again.
    assert all(start + count <= SECTORS for start, count in commands)
    assert set(commands) == {(138, 22)}

    assert reader.report.alignment is not None
    assert reader.report.alignment.incomplete_reads == len(commands) - 19


def test_aligned_reads_cannot_use_c2() -> None:
    source = drive()
    settings = replace(ALIGNED, use_c2=True)

    with (
        source.open(source.layout.media_id) as session,
        pytest.raises(ValueError, match="C2"),
    ):
        SecureReader(session, source.info, AVAILABLE, settings)


def test_aligned_reads_need_commands_long_enough_for_their_guard_sectors() -> None:
    source = drive()
    info = replace(source.info, max_read_sectors=SectorCount(7))

    with (
        source.open(source.layout.media_id) as session,
        pytest.raises(DeviceError) as raised,
    ):
        SecureReader(session, info, AVAILABLE, ALIGNED)

    assert raised.value.code == DeviceErrorCode.UNSUPPORTED


def test_a_reader_that_does_not_align_reports_no_alignment() -> None:
    source = drive()

    with source.open(source.layout.media_id) as session:
        reader = SecureReader(
            session, source.info, AVAILABLE, SecureSettings(RecoveryQuality.LOW)
        )

        assert reader.report.alignment is None
