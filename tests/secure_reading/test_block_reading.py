"""Secure reading against a scripted virtual drive with independent audio."""

import struct

import pytest

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode
from openaudiocopy.core.extraction.secure.reader import SecureReader
from openaudiocopy.core.models.disc import DiscLayout, DiscTrack
from openaudiocopy.core.models.measurements import ReadEffort
from openaudiocopy.core.models.recovery import (
    RecoveryPhase,
    RecoveryProgress,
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

SECTORS = 60
FRAMES = 588
PCM = b"".join(
    struct.pack("<I", ((i + 1) * 0x9E3779B9) & 0xFFFFFFFF)
    for i in range(SECTORS * FRAMES)
)
AVAILABLE = SampleRange(SampleFramePosition(0), SampleFramePosition(SECTORS * FRAMES))
LOW = SecureSettings(RecoveryQuality.LOW)
LOW_C2 = SecureSettings(RecoveryQuality.LOW, use_c2=True)


def drive(faults: tuple[ReadFault, ...] = ()) -> VirtualDrive:
    layout = DiscLayout(
        "secure-reading-fixture",
        (DiscTrack(1, SectorAddress(0), SectorAddress(SECTORS)),),
        SectorAddress(SECTORS),
    )
    return VirtualDrive(layout, MemoryPcm(PCM), faults=faults)


def frames(start: int, end: int) -> SampleRange:
    return SampleRange(SampleFramePosition(start), SampleFramePosition(end))


def read(
    source: VirtualDrive,
    settings: SecureSettings,
    start: int,
    count: int,
    events: list[RecoveryProgress] | None = None,
) -> tuple[bytes, SecureReader]:
    with source.open(source.layout.media_id) as session:
        reader = SecureReader(
            session,
            source.info,
            AVAILABLE,
            settings,
            None if events is None else events.append,
        )
        block = reader.read(
            SectorAddress(start), SectorCount(count), CancellationToken()
        )
    return block.pcm, reader


@pytest.mark.parametrize("sectors", [1, 2, 20, 45, 60])
def test_two_identical_reads_deliver_each_block(sectors: int) -> None:
    pcm, reader = read(drive(), LOW, 0, sectors)

    assert pcm == PCM[: sectors * 2352]
    assert reader.report.status == RecoveryStatus.CONSISTENT
    assert reader.report.read_commands == 2 * -(-sectors // 20)
    assert not reader.report.reread_ranges
    assert not reader.report.suspicious_ranges


def test_one_unflagged_read_delivers_a_block_with_c2() -> None:
    pcm, reader = read(drive(), LOW_C2, 5, 30)

    assert pcm == PCM[5 * 2352 : 35 * 2352]
    assert reader.report.status == RecoveryStatus.C2_CLEAN
    assert reader.report.read_commands == 2


def test_a_differing_read_is_settled_by_one_round() -> None:
    source = drive((ReadFault(2, FaultKind.CORRUPT, corrupt_frames=(7,)),))
    events: list[RecoveryProgress] = []

    pcm, reader = read(source, LOW, 0, 4, events)

    assert pcm == PCM[: 4 * 2352]
    assert reader.report.status == RecoveryStatus.RECOVERED
    assert reader.report.read_commands == 2 + 16
    assert reader.report.reread_ranges == (frames(0, 4 * FRAMES),)
    assert not reader.report.suspicious_ranges
    assert [event.attempt for event in events[:-1]] == list(range(1, 17))
    assert all(event.limit == 16 for event in events)
    assert all(event.phase == RecoveryPhase.REREADING for event in events[:-1])
    assert events[-1].phase == RecoveryPhase.RECOVERED
    assert events[-1].open_frames == 0


def test_a_flagged_read_is_settled_by_one_round_with_c2() -> None:
    source = drive((ReadFault(1, FaultKind.C2_ERROR, c2_masks=((9, 0x3),)),))

    pcm, reader = read(source, LOW_C2, 0, 4)

    assert pcm == PCM[: 4 * 2352]
    assert reader.report.status == RecoveryStatus.RECOVERED
    assert reader.report.read_commands == 1 + 16
    assert reader.report.c2_marked_frames == 1


def test_an_evenly_split_frame_is_delivered_and_reported() -> None:
    faults = tuple(
        ReadFault(call, FaultKind.CORRUPT, corrupt_frames=(7,))
        for call in range(1, 19, 2)
    )

    events: list[RecoveryProgress] = []

    pcm, reader = read(drive(faults), LOW, 0, 4, events)

    # Eight of sixteen rereads return each value, so neither is a majority.
    assert len(pcm) == 4 * 2352
    assert pcm[:28] == PCM[:28] and pcm[32:] == PCM[32 : 4 * 2352]
    assert reader.report.status == RecoveryStatus.SUSPICIOUS
    assert reader.report.read_commands == 2 + 16
    assert reader.report.suspicious_ranges == (frames(7, 8),)
    assert reader.report.reread_ranges == (frames(0, 4 * FRAMES),)
    assert events[-1].phase == RecoveryPhase.SUSPICIOUS


def test_a_later_round_settles_what_the_first_left_open() -> None:
    faults = tuple(
        ReadFault(call, FaultKind.CORRUPT, corrupt_frames=(7,))
        for call in range(1, 19, 2)
    )
    events: list[RecoveryProgress] = []

    pcm, reader = read(
        drive(faults), SecureSettings(RecoveryQuality.MEDIUM), 0, 4, events
    )

    assert pcm == PCM[: 4 * 2352]
    assert reader.report.status == RecoveryStatus.RECOVERED
    assert reader.report.read_commands == 2 + 32
    assert not reader.report.suspicious_ranges
    assert events[15].open_frames == 4 * FRAMES
    assert events[16].open_frames == 1


def test_a_block_no_command_can_read_is_delivered_as_silence() -> None:
    # Its two ordinary reads fail, so it is read sector by sector. Its first
    # three sectors fail as well, which ends the attempt.
    faults = tuple(ReadFault(call, FaultKind.READ_ERROR) for call in range(3, 8))

    pcm, reader = read(drive(faults), LOW, 0, 25)

    assert pcm == PCM[: 20 * 2352] + bytes(5 * 2352)
    assert reader.report.status == RecoveryStatus.SUSPICIOUS
    assert reader.report.read_errors == 2 + 3
    assert reader.report.read_commands == 2 + 2 + 3
    # The two repeated sectors before the block were delivered and stand.
    assert reader.report.suspicious_ranges == (frames(20 * FRAMES, 25 * FRAMES),)
    assert reader.report.reread_ranges == (frames(20 * FRAMES, 25 * FRAMES),)


def test_reading_continues_after_an_unreadable_block() -> None:
    # Two failed commands for the block, then one for each of its first
    # three sectors.
    faults = tuple(ReadFault(call, FaultKind.READ_ERROR) for call in range(1, 6))

    pcm, reader = read(drive(faults), LOW, 0, 40)

    assert pcm == bytes(20 * 2352) + PCM[20 * 2352 : 40 * 2352]
    assert reader.report.suspicious_ranges == (frames(0, 20 * FRAMES),)
    assert reader.report.reread_ranges == (frames(0, 20 * FRAMES),)
    assert reader.report.read_commands == 2 + 3 + 2


def test_repeatable_audio_from_another_position_is_reported() -> None:
    # Every command for the second block returns audio 100 frames late. The
    # reads agree with each other but not with the block delivered before.
    faults = tuple(
        ReadFault(call, FaultKind.SHIFT, shift_frames=100) for call in range(3, 21)
    )

    pcm, reader = read(drive(faults), LOW, 0, 40)

    # Nothing shows which of the two blocks is displaced, so both are reported.
    assert pcm[: 20 * 2352] == PCM[: 20 * 2352]
    assert reader.report.status == RecoveryStatus.SUSPICIOUS
    assert reader.report.suspicious_ranges == (frames(0, 40 * FRAMES),)


def test_a_cached_response_is_not_a_second_read() -> None:
    source = drive((ReadFault(2, FaultKind.CACHED),))

    pcm, reader = read(source, LOW, 0, 4)

    assert pcm == PCM[: 4 * 2352]
    assert reader.report.nonfresh_reads == 1
    assert reader.report.status == RecoveryStatus.RECOVERED


def test_changed_media_stops_reading() -> None:
    source = drive((ReadFault(2, FaultKind.MEDIA_CHANGE),))

    with pytest.raises(DeviceError) as error:
        read(source, LOW, 0, 4)

    assert error.value.code == DeviceErrorCode.MEDIA_CHANGED


def test_each_block_reports_its_planned_and_actual_work() -> None:
    source = drive((ReadFault(4, FaultKind.CORRUPT, corrupt_frames=(3,)),))
    efforts: list[ReadEffort] = []

    with source.open(source.layout.media_id) as session:
        reader = SecureReader(
            session, source.info, AVAILABLE, LOW, effort=efforts.append
        )
        reader.read(SectorAddress(0), SectorCount(30), CancellationToken())

    assert efforts == [
        ReadEffort(frames(0, 20 * FRAMES), baseline_sectors=40, requested_sectors=40),
        ReadEffort(
            frames(20 * FRAMES, 30 * FRAMES),
            baseline_sectors=24,
            requested_sectors=18 * 12,
        ),
    ]


def test_requests_outside_the_available_audio_are_rejected() -> None:
    source = drive()

    with source.open(source.layout.media_id) as session:
        reader = SecureReader(session, source.info, AVAILABLE, LOW)
        with pytest.raises(DeviceError) as error:
            reader.read(SectorAddress(50), SectorCount(11), CancellationToken())
        with pytest.raises(ValueError, match="Raw device features"):
            reader.read(SectorAddress(0), SectorCount(1), CancellationToken(), c2=True)

    assert error.value.code == DeviceErrorCode.OUT_OF_RANGE
    assert reader.report.status == RecoveryStatus.NOT_RUN


def test_a_pass_cancelled_while_rereading_does_not_report_clean_reads() -> None:
    source = drive((ReadFault(1, FaultKind.C2_ERROR, c2_masks=((9, 0x3),)),))
    cancel = CancellationToken()
    efforts: list[ReadEffort] = []

    def stop_at_first_reread(event: RecoveryProgress) -> None:
        cancel.cancel()

    with source.open(source.layout.media_id) as session:
        reader = SecureReader(
            session,
            source.info,
            AVAILABLE,
            LOW_C2,
            stop_at_first_reread,
            effort=efforts.append,
        )
        with pytest.raises(JobCancelled):
            reader.read(SectorAddress(0), SectorCount(4), cancel)

    assert reader.report.status == RecoveryStatus.SUSPICIOUS
    assert reader.report.reread_ranges == (frames(0, 4 * FRAMES),)
    assert reader.report.suspicious_ranges == (frames(0, 4 * FRAMES),)
    assert efforts == [
        ReadEffort(frames(0, 4 * FRAMES), baseline_sectors=4, requested_sectors=8)
    ]
