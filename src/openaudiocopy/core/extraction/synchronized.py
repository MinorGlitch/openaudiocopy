"""Fast mode: Exact Audio Copy's synchronized reading.

Each command reads a block of audio together with the end of the audio
delivered before it and a few guard sectors around them. Where that known
audio lies in the command's audio shows how far from its address the drive
began, so a drive without accurate stream still delivers continuous audio.

A command whose known audio is found nowhere exactly is issued again, at most
three times in all. Then its audio is placed at the nearest match and the
block is reported as a timing problem, as EAC's log reports it. Nothing is
read twice for comparison: Fast is not a secure mode.
"""

from dataclasses import dataclass

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import (
    DeviceError,
    DeviceErrorCode,
    ReadBlock,
    ReadSession,
)
from openaudiocopy.core.models.disc import DiscLayout, DriveInfo
from openaudiocopy.core.models.recovery import ReadAlignment, RecoveryReport
from openaudiocopy.core.models.units import (
    FRAMES_PER_SECTOR,
    SECTOR_BYTES,
    SampleRange,
    SectorAddress,
    SectorCount,
    sector_position,
)

from .secure.alignment import GUARD_SECTORS, audio_from, holds_position, locate
from .sequential import validate_read

# Audio a command reads beyond its own block: EAC's 22-sector command reads a
# 20-sector block and repeats the two sectors before it.
BLOCK_SECTORS = 20
OVERLAP_SECTORS = 2
# A command that does not hold the known audio exactly is issued this often
# before its nearest match is taken.
ATTEMPTS = 3


@dataclass(slots=True)
class _Statistics:
    read_commands: int = 0
    unmatched_reads: int = 0
    shifted_reads: int = 0
    minimum_shift_frames: int = 0
    maximum_shift_frames: int = 0

    def note_shift(self, frames: int) -> None:
        if not frames:
            return
        shifts = [frames]
        if self.shifted_reads:
            shifts += [self.minimum_shift_frames, self.maximum_shift_frames]
        self.minimum_shift_frames = min(shifts)
        self.maximum_shift_frames = max(shifts)
        self.shifted_reads += 1


class SynchronizedReader:
    def __init__(
        self, session: ReadSession, drive: DriveInfo, available: SampleRange
    ) -> None:
        if (
            available.start % FRAMES_PER_SECTOR
            or available.end % FRAMES_PER_SECTOR
            or not available.frames
        ):
            raise ValueError("Fast mode needs a nonempty sector-aligned audio region")
        if drive.max_read_sectors < OVERLAP_SECTORS + 2 * GUARD_SECTORS + 1:
            raise DeviceError(
                DeviceErrorCode.UNSUPPORTED,
                "Fast mode needs longer commands than this drive accepts",
            )

        self._session = session
        self._available = available
        # A block and its overlap, within what one command may read.
        self._block_limit = min(
            BLOCK_SECTORS, drive.max_read_sectors - OVERLAP_SECTORS - 2 * GUARD_SECTORS
        )
        # The end of the audio delivered last, and the sector where it ends.
        self._tail = b""
        self._tail_end: SectorAddress | None = None
        self._statistics = _Statistics()
        self._timing: list[SampleRange] = []

    @property
    def layout(self) -> DiscLayout:
        return self._session.layout

    @property
    def report(self) -> RecoveryReport:
        """The commands issued and the blocks placed at their nearest match."""
        statistics = self._statistics
        return RecoveryReport(
            read_commands=statistics.read_commands,
            out_of_step_ranges=_merged(self._timing),
            alignment=ReadAlignment(
                unmatched_reads=statistics.unmatched_reads,
                shifted_reads=statistics.shifted_reads,
                minimum_shift_frames=statistics.minimum_shift_frames,
                maximum_shift_frames=statistics.maximum_shift_frames,
            ),
        )

    def read(
        self,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
        *,
        bypass_cache: bool = False,
        c2: bool = False,
    ) -> ReadBlock:
        if c2:
            raise DeviceError(DeviceErrorCode.UNSUPPORTED, "Fast mode reads no C2")
        pcm = bytearray()
        position = start
        while position < start + count:
            size = SectorCount(min(self._block_limit, start + count - position))
            pcm += self._block(position, size, cancel, bypass_cache)
            position = SectorAddress(position + size)
        return ReadBlock(self.layout.media_id, start, bytes(pcm), fresh=True)

    def _block(
        self,
        first: SectorAddress,
        size: SectorCount,
        cancel: CancellationToken,
        bypass_cache: bool,
    ) -> bytes:
        known = self._tail if self._tail_end == first else b""
        if known and holds_position(known):
            pcm = self._aligned(first, size, known, cancel, bypass_cache)
        else:
            # Nothing to line it up by: the audio is taken at its address, as a
            # burst read takes it.
            pcm = self._command(first, size, cancel, bypass_cache).pcm

        self._tail = pcm[-OVERLAP_SECTORS * SECTOR_BYTES :]
        self._tail_end = SectorAddress(first + size)
        return pcm

    def _aligned(
        self,
        first: SectorAddress,
        size: SectorCount,
        known: bytes,
        cancel: CancellationToken,
        bypass_cache: bool,
    ) -> bytes:
        """The block's audio, placed after the known audio that precedes it."""
        reference = first - len(known) // SECTOR_BYTES
        lower = self._available.start // FRAMES_PER_SECTOR
        upper = self._available.end // FRAMES_PER_SECTOR
        window_first = SectorAddress(max(lower, reference - GUARD_SECTORS))
        window_end = min(upper, first + size + GUARD_SECTORS)
        window = SectorCount(window_end - window_first)

        nearest = None
        for _ in range(ATTEMPTS):
            read = self._command(window_first, window, cancel, bypass_cache)
            expected = (reference - read.start) * SECTOR_BYTES
            found = locate(read.pcm, known, expected)
            # The block begins where the known audio ends.
            begin = found.offset + len(known)
            pcm = audio_from(read.pcm, begin, size * SECTOR_BYTES, b"")
            if found.exact and pcm is not None:
                self._statistics.note_shift(found.shift_frames)
                return pcm
            self._statistics.unmatched_reads += 1
            nearest = pcm if pcm is not None else nearest

        self._timing.append(
            SampleRange(
                sector_position(first), sector_position(SectorAddress(first + size))
            )
        )
        if nearest is not None:
            return nearest
        # Even the nearest match left the block incomplete: take it at its address.
        return self._command(first, size, cancel, bypass_cache).pcm

    def _command(
        self,
        first: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
        bypass_cache: bool,
    ) -> ReadBlock:
        cancel.check()
        self._statistics.read_commands += 1
        block = self._session.read(first, count, cancel, bypass_cache=bypass_cache)
        validate_read(block, first, count, self.layout.media_id)
        return block


def _merged(ranges: list[SampleRange]) -> tuple[SampleRange, ...]:
    merged: list[SampleRange] = []
    for item in sorted(ranges, key=lambda value: value.start):
        if merged and item.start <= merged[-1].end:
            last = merged.pop()
            item = SampleRange(last.start, max(last.end, item.end))
        merged.append(item)
    return tuple(merged)
