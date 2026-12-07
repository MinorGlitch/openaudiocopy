"""Authored damage to single sector reads; the album's clean audio never changes.

Each damage scenario alters what the simulated drive returns for a few sectors,
depending on how often a connection has read them, or, for concealment, on
how often it has come back to them. Expected audio and service
responses always come from the undamaged album.
"""

from openaudiocopy.core.devices import DeviceError, DeviceErrorCode
from openaudiocopy.core.models.disc import DiscLayout
from openaudiocopy.core.models.units import FRAMES_PER_SECTOR, SECTOR_BYTES

from .catalog import Scenario

FRAME_BYTES = 4
SAMPLE_BYTES = 2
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

# Sectors after the start of the first track that the drive conceals.
CONCEALED_SECTOR_OFFSETS = range(90, 92)
# A command that ends or begins this far from the concealed sectors takes the
# pickup away from them; the next command over them begins another visit.
CONCEALMENT_DISTANCE = 64
# Uncorrectable frames are spread by the CIRC interleave: one sample of one
# frame in this many is interpolated, the channel alternating.
CONCEALMENT_SPACING = 24
# Commands of a visit return the true audio when their count leaves this
# remainder after division by CLEAN_COMMAND_INTERVAL: the second command, then
# every fifth. The others conceal, so they outvote the true audio 13 or 12 to 3
# or 4 in every round of 16.
CLEAN_COMMAND_INTERVAL = 5
CLEAN_COMMAND_REMAINDER = 2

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
    if scenario == Scenario.STEADY_C2:
        return range(first.start, first.end)

    return range(0)


def concealed_sectors(scenario: Scenario, layout: DiscLayout) -> range:
    """Sectors the drive conceals; empty for every other scenario."""
    if scenario != Scenario.CONCEALED:
        return range(0)

    first = layout.tracks[0].start
    return range(
        first + CONCEALED_SECTOR_OFFSETS.start, first + CONCEALED_SECTOR_OFFSETS.stop
    )


class Concealment:
    """Follow a drive's visits to the sectors it conceals.

    An uncorrectable frame is interpolated from its neighbours. Most commands
    of one visit interpolate the same frames, so a vote confirms them, and the
    next visit interpolates others. Test and Copy reach the sectors on
    separate visits and settle on different audio.
    """

    def __init__(self, sectors: range) -> None:
        self.sectors = sectors
        self.visits = 0
        self._commands = 0
        self._away = True

    def visit(self, start: int, count: int) -> int | None:
        """Count one command; return the visit whose frames it conceals.

        None means that the command does not cover the sectors or returns
        their true audio.
        """
        if not self.sectors:
            return None

        end = start + count
        if (
            end <= self.sectors.start - CONCEALMENT_DISTANCE
            or start >= self.sectors.stop + CONCEALMENT_DISTANCE
        ):
            self._away = True
            return None
        if end <= self.sectors.start or start >= self.sectors.stop:
            return None

        if self._away:
            self.visits += 1
            self._commands = 0
            self._away = False
        self._commands += 1
        if self._commands % CLEAN_COMMAND_INTERVAL == CLEAN_COMMAND_REMAINDER:
            return None
        return self.visits


def concealed_frames(visit: int) -> range:
    """The stereo frames of each concealed sector that a visit interpolates.

    Visits alternate between two sets, half the spacing apart. The first and
    last frames of a sector are never concealed, so both neighbours lie in it.
    """
    first = CONCEALMENT_SPACING // 4 + (visit % 2) * CONCEALMENT_SPACING // 2
    return range(first, FRAMES_PER_SECTOR - 1, CONCEALMENT_SPACING)


def conceal(pcm: bytes, visit: int) -> tuple[bytes, bytes]:
    """Return a sector with the frames of one visit interpolated, and C2 pointers.

    Each concealed sample is the floor of the mean of the same channel's
    samples in the frames either side, which the drive read correctly.
    """
    data = bytearray(pcm)
    positions = []
    for index, frame in enumerate(concealed_frames(visit)):
        offset = frame * FRAME_BYTES + (index % 2) * SAMPLE_BYTES
        before = _sample(pcm, offset - FRAME_BYTES)
        after = _sample(pcm, offset + FRAME_BYTES)
        data[offset : offset + SAMPLE_BYTES] = ((before + after) // 2).to_bytes(
            SAMPLE_BYTES, "little", signed=True
        )
        positions.extend((offset, offset + 1))
    return bytes(data), _c2_pointers(tuple(positions))


def _sample(pcm: bytes, offset: int) -> int:
    return int.from_bytes(pcm[offset : offset + SAMPLE_BYTES], "little", signed=True)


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

    if scenario == Scenario.STEADY_C2:
        # The audio is sound, yet every read flags the same byte of it.
        return pcm, _c2_pointers((DAMAGED_BYTE,))

    if scenario == Scenario.STEADY_C2:
        # The audio is sound, yet every read flags the same byte of it.
        return pcm, _c2_pointers((DAMAGED_BYTE,))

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
