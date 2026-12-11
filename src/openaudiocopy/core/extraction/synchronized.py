"""Fast mode: Exact Audio Copy's synchronized reading.

Each command reads a block of audio together with the end of the audio
delivered before it and a few guard sectors around them. Where that known
audio lies in the command's audio shows how far from its address the drive
began, so a drive without accurate stream still delivers continuous audio.

A track's first command has no audio of its own before it. With
Synchronize between tracks, the audio delivered last of the track before it
stands in where that track ends at the sector this one begins.

A command whose known audio is found nowhere exactly is issued again, at most
three times in all. Then its audio is placed at the nearest match and the
block is reported as a timing problem, as EAC's log reports it. Nothing is
read twice for comparison: Fast is not a secure mode.
"""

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
    merge_ranges,
    sector_position,
)

from .secure.alignment import (
    GUARD_SECTORS,
    AlignmentCounts,
    KnownAudio,
    holds_position,
    read_aligned,
)
from .secure.reader import DeliveredTail
from .sequential import validate_read

# Audio a command reads beyond its own block: EAC's 22-sector command reads a
# 20-sector block and repeats the two sectors before it.
BLOCK_SECTORS = 20
OVERLAP_SECTORS = 2


class SynchronizedReader:
    def __init__(
        self,
        session: ReadSession,
        drive: DriveInfo,
        available: SampleRange,
        *,
        earlier: tuple[DeliveredTail, ...] = (),
    ) -> None:
        """Prepare to read within `available`.

        `earlier` is what readers of earlier passes delivered last, oldest
        first. A read that begins where one of them ends is lined up with it.
        """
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
        self._earlier = earlier
        self._read_commands = 0
        self._alignment = AlignmentCounts()
        self._timing: list[SampleRange] = []

    @property
    def layout(self) -> DiscLayout:
        return self._session.layout

    @property
    def delivered_tail(self) -> DeliveredTail | None:
        """The audio delivered last, for the reader of a later pass.

        Nothing compared it, so a secure reader takes no audio as confirmed
        from it.
        """
        if self._tail_end is None or not self._tail:
            return None

        return DeliveredTail(end=self._tail_end, pcm=self._tail, confirmed=False)

    @property
    def report(self) -> RecoveryReport:
        """The commands issued and the blocks placed at their nearest match."""
        counted = self._alignment
        return RecoveryReport(
            read_commands=self._read_commands,
            out_of_step_ranges=merge_ranges(self._timing),
            alignment=ReadAlignment(
                unmatched_reads=counted.unmatched_reads,
                shifted_reads=counted.shifted_reads,
                minimum_shift_frames=counted.minimum_shift_frames,
                maximum_shift_frames=counted.maximum_shift_frames,
                incomplete_reads=counted.incomplete_reads,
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
        known = self._tail if self._tail_end == first else self._earlier_tail(first)
        if known and holds_position(known):
            pcm = self._aligned(first, size, known, cancel, bypass_cache)
        else:
            # Nothing to line it up by: the audio is taken at its address, as a
            # burst read takes it.
            pcm = self._command(first, size, cancel, bypass_cache).pcm

        self._tail = pcm[-OVERLAP_SECTORS * SECTOR_BYTES :]
        self._tail_end = SectorAddress(first + size)
        return pcm

    def _earlier_tail(self, first: SectorAddress) -> bytes:
        """The end of an earlier pass's audio that ends where `first` begins."""
        for tail in reversed(self._earlier):
            if tail.end == first:
                return tail.pcm[-OVERLAP_SECTORS * SECTOR_BYTES :]
        return b""

    def _aligned(
        self,
        first: SectorAddress,
        size: SectorCount,
        known: bytes,
        cancel: CancellationToken,
        bypass_cache: bool,
    ) -> bytes:
        """The block's audio, placed after the known audio that precedes it.

        The command reads the known audio with the block, as the secure
        reader's commands do; the known audio is then cut off again.
        """
        command_first = SectorAddress(first - len(known) // SECTOR_BYTES)
        aligned = read_aligned(
            lambda start, count: self._command(start, count, cancel, bypass_cache),
            self._available,
            command_first,
            SectorCount(size + len(known) // SECTOR_BYTES),
            KnownAudio(sector=command_first, pcm=known),
            self._alignment,
        )
        if not aligned.exact or aligned.read is None:
            self._timing.append(
                SampleRange(
                    sector_position(first), sector_position(SectorAddress(first + size))
                )
            )
        if aligned.read is not None:
            return aligned.read.pcm[len(known) :]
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
        self._read_commands += 1
        block = self._session.read(first, count, cancel, bypass_cache=bypass_cache)
        validate_read(block, first, count, self.layout.media_id)
        return block
