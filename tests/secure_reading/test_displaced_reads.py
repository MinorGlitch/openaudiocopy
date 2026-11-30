"""Locating reads that returned intact audio from another disc position."""

import random

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.extraction.secure.displacement import displacement_frames
from openaudiocopy.core.extraction.secure.reader import SecureReader
from openaudiocopy.core.models.disc import DiscLayout, DiscTrack
from openaudiocopy.core.models.recovery import (
    DisplacedReads,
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
SECTOR = FRAMES * 4
AUDIO = random.Random(1911).randbytes(SECTORS * SECTOR)

# A read of sectors 30 to 39, requested where 30 sectors of audio are known.
ADDRESS = 30 * SECTOR
READ_SECTORS = 10


def audio(first_frame: int, sectors: int = READ_SECTORS) -> bytes:
    return AUDIO[first_frame * 4 : first_frame * 4 + sectors * SECTOR]


def test_a_read_at_its_address_is_not_displaced() -> None:
    assert displacement_frames(audio(30 * FRAMES), AUDIO, ADDRESS) is None


def test_wrong_samples_at_the_address_are_not_a_displacement() -> None:
    read = bytearray(audio(30 * FRAMES))
    for sector in range(READ_SECTORS):
        read[sector * SECTOR + 40] ^= 0x55

    assert displacement_frames(bytes(read), AUDIO, ADDRESS) is None


def test_earlier_audio_is_located_behind_the_address() -> None:
    known = AUDIO[: 32 * SECTOR]

    assert displacement_frames(audio(30 * FRAMES - 5_400), known, ADDRESS) == -5_400


def test_later_audio_is_located_ahead_of_the_address() -> None:
    assert displacement_frames(audio(30 * FRAMES + 2_000), AUDIO, ADDRESS) == 2_000


def test_a_read_that_jumps_back_part_way_is_located_by_what_follows() -> None:
    read = audio(30 * FRAMES, 4) + audio(34 * FRAMES - 5_400, 6)

    assert displacement_frames(read, AUDIO, ADDRESS) == -5_400


def test_displaced_audio_with_damage_is_located_by_its_intact_sectors() -> None:
    read = bytearray(audio(30 * FRAMES - 5_400))
    for sector in range(3):
        read[sector * SECTOR + 40] ^= 0x55

    assert displacement_frames(bytes(read), AUDIO, ADDRESS) == -5_400


def test_one_sector_found_elsewhere_is_not_enough() -> None:
    read = bytearray(random.Random(7).randbytes(READ_SECTORS * SECTOR))
    read[:SECTOR] = audio(12 * FRAMES, 1)

    assert displacement_frames(bytes(read), AUDIO, ADDRESS) is None


def test_audio_that_is_nowhere_in_the_known_audio_is_not_located() -> None:
    read = random.Random(7).randbytes(READ_SECTORS * SECTOR)

    assert displacement_frames(read, AUDIO, ADDRESS) is None


def test_silence_identifies_no_position() -> None:
    known = AUDIO[: 10 * SECTOR] + bytes(10 * SECTOR) + AUDIO[20 * SECTOR :]

    assert displacement_frames(bytes(READ_SECTORS * SECTOR), known, ADDRESS) is None


def test_audio_that_occurs_twice_identifies_no_position() -> None:
    known = audio(10 * FRAMES) + audio(10 * FRAMES) + AUDIO[20 * SECTOR :]

    assert displacement_frames(audio(10 * FRAMES), known, ADDRESS) is None


def test_a_match_between_two_stereo_frames_is_not_a_position() -> None:
    known = AUDIO[: 30 * SECTOR] + bytes(2) + audio(10 * FRAMES) + bytes(2)

    assert displacement_frames(audio(10 * FRAMES), known[:ADDRESS], ADDRESS) == (
        -20 * FRAMES
    )
    assert displacement_frames(audio(10 * FRAMES), known[ADDRESS:], 0) is None


AVAILABLE = SampleRange(SampleFramePosition(0), SampleFramePosition(SECTORS * FRAMES))
LOW = SecureSettings(RecoveryQuality.LOW)
THIRD_BLOCK = SampleRange(
    SampleFramePosition(40 * FRAMES), SampleFramePosition(60 * FRAMES)
)


def read_all(faults: tuple[ReadFault, ...]) -> tuple[bytes, SecureReader]:
    layout = DiscLayout(
        "displaced-reads-fixture",
        (DiscTrack(1, SectorAddress(0), SectorAddress(SECTORS)),),
        SectorAddress(SECTORS),
    )
    source = VirtualDrive(layout, MemoryPcm(AUDIO), faults=faults)

    with source.open(layout.media_id) as session:
        reader = SecureReader(session, source.info, AVAILABLE, LOW)
        block = reader.read(SectorAddress(0), SectorCount(SECTORS), CancellationToken())

    return block.pcm, reader


def test_rereads_from_earlier_on_the_disc_are_outvoted_and_recorded() -> None:
    # Two commands deliver each of the first two blocks. The third block's
    # first command and three of its sixteen rereads return audio from 5,400
    # frames earlier.
    faults = tuple(
        ReadFault(call, FaultKind.SHIFT, shift_frames=-5_400) for call in (5, 8, 11, 14)
    )

    pcm, reader = read_all(faults)

    assert pcm == AUDIO
    assert reader.report.status == RecoveryStatus.RECOVERED
    assert reader.report.reread_ranges == (THIRD_BLOCK,)
    assert reader.report.displaced_reads == (
        DisplacedReads(THIRD_BLOCK, (-5_400, -5_400, -5_400)),
    )


def test_a_reread_block_without_displaced_reads_records_none() -> None:
    pcm, reader = read_all((ReadFault(5, FaultKind.CORRUPT, corrupt_frames=(7,)),))

    assert pcm == AUDIO
    assert reader.report.status == RecoveryStatus.RECOVERED
    assert not reader.report.displaced_reads


def test_displaced_rereads_are_located_after_a_block_with_an_open_end() -> None:
    # Half of the second block's reads have a wrong frame in its last sector,
    # so the third block is not compared with it. The audio delivered before
    # still shows where the third block's displaced rereads came from.
    last_sector_frame = 21 * FRAMES + 7
    split = tuple(
        ReadFault(call, FaultKind.CORRUPT, corrupt_frames=(last_sector_frame,))
        for call in range(3, 21, 2)
    )
    displaced = tuple(
        ReadFault(call, FaultKind.SHIFT, shift_frames=-5_400)
        for call in (21, 24, 27, 30)
    )

    _, reader = read_all(split + displaced)

    assert reader.report.status == RecoveryStatus.SUSPICIOUS
    assert reader.report.displaced_reads == (
        DisplacedReads(THIRD_BLOCK, (-5_400, -5_400, -5_400)),
    )
