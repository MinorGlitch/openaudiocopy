"""Authored damage to single sector reads; the album's clean audio never changes.

Each damage scenario alters what the simulated drive returns for a few sectors,
depending on how often a connection has read them. Expected audio and service
responses always come from the undamaged album.
"""

from openaudiocopy.core.devices import DeviceError, DeviceErrorCode
from openaudiocopy.core.models.disc import DiscLayout
from openaudiocopy.core.models.units import SECTOR_BYTES

from .catalog import Scenario

FRAME_BYTES = 4
C2_POINTER_BYTES = SECTOR_BYTES // 8
NO_C2_POINTERS = bytes(C2_POINTER_BYTES)

# Sectors after the start of the first track, or of its pregap in gap scenarios.
SINGLE_SECTOR_OFFSET = 90
BIT_ERROR_SECTOR_OFFSET = 20
SCATTERED_SECTOR_OFFSETS = range(16, 48)

# The damaged byte belongs to stereo frame 100 of its sector.
DAMAGED_BYTE = 400
DAMAGE = 0x55

# Stereo frames damaged in every sector of the scattered passage.
SCATTERED_FRAMES = (50, 51, 53, 54)

# A drive that loses its position returns audio from this much later.
LOST_POSITION_FRAMES = 150

# One turn of the spiral near the start of a disc recorded at 1.3 m/s. A pickup
# knocked onto the preceding turn returns audio from this much earlier.
SKIPPED_TURN_FRAMES = 5_330

_SINGLE_SECTOR = (
    Scenario.RECOVERABLE,
    Scenario.REPEATED_ERRORS,
    Scenario.CORRELATED_ERRORS,
    Scenario.DAMAGED,
    Scenario.UNREADABLE,
)
_GAP = (Scenario.GAP_RECOVERABLE, Scenario.GAP_UNREADABLE)


def damaged_sectors(scenario: Scenario, layout: DiscLayout) -> range:
    """Sectors whose reads the scenario damages; empty for every other scenario."""
    first = layout.tracks[0]

    if scenario in _GAP:
        sector = first.pregap_start + SINGLE_SECTOR_OFFSET
        return range(sector, sector + 1)
    if scenario in _SINGLE_SECTOR:
        sector = first.start + SINGLE_SECTOR_OFFSET
        return range(sector, sector + 1)
    if scenario == Scenario.BIT_RECOVERY:
        sector = first.start + BIT_ERROR_SECTOR_OFFSET
        return range(sector, sector + 1)
    if scenario == Scenario.DENSE_ERRORS:
        return range(
            first.start + SCATTERED_SECTOR_OFFSETS.start,
            first.start + SCATTERED_SECTOR_OFFSETS.stop,
        )

    return range(0)


def lost_position_sector(layout: DiscLayout) -> int:
    """The sector whose commands return audio from another position."""
    return layout.tracks[0].start + SINGLE_SECTOR_OFFSET


def scratched_sector(layout: DiscLayout) -> int:
    """The sector at which some commands skip back one turn of the disc."""
    return layout.tracks[0].start + SINGLE_SECTOR_OFFSET


def skips_turn(attempt: int) -> bool:
    """Whether the nth command over the scratch loses the turn it was on."""
    # The first command skips, so rereading starts with or without C2. Two
    # commands in three stay on course and outvote the rest.
    return attempt % 3 == 1


def scratch_pointers() -> bytes:
    """C2 pointers of the scratched sector in a command that skipped."""
    return _c2_pointers((DAMAGED_BYTE,))


def read_damaged_sector(
    scenario: Scenario, pcm: bytes, attempt: int
) -> tuple[bytes, bytes]:
    """Return one damaged sector's audio and C2 pointers for its nth read."""
    if scenario in (Scenario.UNREADABLE, Scenario.GAP_UNREADABLE):
        raise DeviceError(DeviceErrorCode.READ_FAILED, "Unreadable virtual sector")

    if scenario in (Scenario.RECOVERABLE, Scenario.GAP_RECOVERABLE):
        # Only the first read is damaged, and the drive reports it.
        if attempt > 1:
            return pcm, NO_C2_POINTERS
        return _damaged(pcm, (DAMAGED_BYTE,)), _c2_pointers((DAMAGED_BYTE,))

    if scenario == Scenario.DAMAGED:
        # Every read returns the same wrong value without a C2 pointer.
        return _damaged(pcm, (DAMAGED_BYTE,)), NO_C2_POINTERS

    if scenario == Scenario.REPEATED_ERRORS:
        if attempt > 2:
            return pcm, NO_C2_POINTERS
        return _damaged(pcm, (DAMAGED_BYTE,)), NO_C2_POINTERS

    if scenario == Scenario.CORRELATED_ERRORS:
        # Three reads in four return the same wrong value. The first one is
        # flagged, and the second is correct, so rereading starts with or
        # without C2. No later read is flagged.
        if attempt % 4 == 2:
            return pcm, NO_C2_POINTERS
        if attempt == 1:
            return _damaged(pcm, (DAMAGED_BYTE,)), _c2_pointers((DAMAGED_BYTE,))
        return _damaged(pcm, (DAMAGED_BYTE,)), NO_C2_POINTERS

    if scenario == Scenario.DENSE_ERRORS:
        # Every read damages one byte of each frame, a different byte each
        # time. No two reads in four return the same frame, yet every byte is
        # correct in three reads of four.
        positions = tuple(
            frame * FRAME_BYTES + (attempt + index) % FRAME_BYTES
            for index, frame in enumerate(SCATTERED_FRAMES)
        )
        return _damaged(pcm, positions), _c2_pointers(positions)

    if scenario == Scenario.BIT_RECOVERY:
        # Every read flips a different bit of one byte. No byte value is
        # returned more than once in eight reads, yet every bit is correct in
        # seven reads of eight.
        data = bytearray(pcm)
        data[DAMAGED_BYTE] ^= 1 << ((attempt - 1) % 8)
        return bytes(data), _c2_pointers((DAMAGED_BYTE,))

    raise ValueError(f"{scenario.name} damages no sector")


def _damaged(pcm: bytes, positions: tuple[int, ...]) -> bytes:
    data = bytearray(pcm)
    for position in positions:
        data[position] ^= DAMAGE
    return bytes(data)


def _c2_pointers(positions: tuple[int, ...]) -> bytes:
    """One pointer bit per audio byte, most significant bit first."""
    pointers = bytearray(C2_POINTER_BYTES)
    for position in positions:
        pointers[position // 8] |= 0x80 >> (position % 8)
    return bytes(pointers)
