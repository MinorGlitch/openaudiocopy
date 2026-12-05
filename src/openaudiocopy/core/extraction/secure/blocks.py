"""The blocks a secure reader reads, and what it found while reading them."""

from dataclasses import dataclass, field, replace

import numpy as np
from numpy.typing import NDArray

from openaudiocopy.core.devices import ReadBlock
from openaudiocopy.core.models.recovery import DisplacedReads, StartSynchronisation
from openaudiocopy.core.models.units import (
    FRAMES_PER_SECTOR,
    SECTOR_BYTES,
    SampleFramePosition,
    SampleRange,
    SectorAddress,
    SectorCount,
)

from .alignment import KnownAudio

# Each command repeats the end of the preceding block. Audio that does not
# continue it came from another position, however often the drive repeats it.
OVERLAP_SECTORS = 2
# A displaced read is looked for this far back: two turns of the disc at its
# outer edge.
RECENT_SECTORS = 48
# A drive can spend seconds on a read before it reports failure. After this
# many failures in a row, a block is left alone for the rest of the round, or
# a block read by sector is given up from the first of them.
UNREADABLE_READS = 3


@dataclass(slots=True)
class RereadState:
    """How far the rereading of one block has come.

    Both arrays cover the block's whole command, repeated sectors included.
    """

    chosen: NDArray[np.uint32]
    open_frames: NDArray[np.bool_]
    rounds: int = 0
    commands: int = 0
    # The ordinal of its first command in the latest round.
    round_first_command: int = 0
    read_errors: int = 0
    # The last vote did not continue the audio before the block.
    out_of_step: bool = False
    # Its last round was given up because its reads kept failing.
    unreadable: bool = False
    displacements: list[int] = field(default_factory=list)


@dataclass(slots=True)
class SweptBlock:
    """One block of a sweep with the ordinary reads of its command."""

    start: SectorAddress
    count: SectorCount
    # Sectors of the block before it that its command repeats.
    lead: SectorCount
    reads: list[ReadBlock | None] = field(default_factory=list)
    # Commands its ordinary reads took: more than one for a read that took a
    # position or was repeated to align it.
    commands: int = 0
    # Of those, the commands that took its position.
    position_commands: int = 0
    read_errors: int = 0
    # Ordinary commands of the block that the drive itself failed.
    failed_commands: int = 0
    # The ordinal of its first ordinary command.
    first_command: int = 0
    reread: RereadState | None = None
    # The position trial reads gave its audio when no usable audio preceded it.
    position: KnownAudio | None = None
    # Its audio shows no position, so its commands are not aligned.
    unplaced: bool = False

    @property
    def command_start(self) -> SectorAddress:
        """The first sector its command reads, repeated sectors included."""
        return SectorAddress(self.start - self.lead)

    @property
    def command_sectors(self) -> SectorCount:
        return SectorCount(self.count + self.lead)

    def reread_state(self) -> RereadState:
        """Its rereading so far, begun from its first ordinary read."""
        if self.reread is None:
            frame_count = self.command_sectors * FRAMES_PER_SECTOR
            # An ordinary read is a better last resort than silence.
            received = next((read for read in self.reads if read is not None), None)
            chosen = np.zeros(frame_count, dtype="<u4")
            if received is not None:
                chosen = np.frombuffer(received.pcm, dtype="<u4").copy()
            self.reread = RereadState(
                chosen=chosen, open_frames=np.ones(frame_count, dtype=np.bool_)
            )
        return self.reread


@dataclass(slots=True)
class Findings:
    """What a secure reader found in the audio, for its report."""

    reread: list[SampleRange] = field(default_factory=list)
    suspicious: list[SampleRange] = field(default_factory=list)
    displaced: list[DisplacedReads] = field(default_factory=list)
    synchronisations: list[StartSynchronisation] = field(default_factory=list)
    out_of_step: list[SampleRange] = field(default_factory=list)


def agreed(
    reads: list[ReadBlock | None], preceding: bytes, *, use_c2: bool
) -> bytes | None:
    """Return the audio of an ordinary pass that found no problem."""
    blocks = [read for read in reads if read is not None]
    if len(blocks) != len(reads):
        return None

    pcm = blocks[0].pcm
    if any(block.pcm != pcm for block in blocks[1:]):
        return None
    if use_c2 and any(
        block.c2_masks is None or any(block.c2_masks) for block in blocks
    ):
        return None
    if not pcm.startswith(preceding):
        return None

    return pcm


def failed_outright(block: SweptBlock) -> bool:
    """Tell whether the drive failed every ordinary command of a splittable block.

    A read that failed because the cache could not be cleared says nothing
    about the block's own command.
    """
    return block.count > 1 and 0 < len(block.reads) == block.failed_commands


def body(block: SweptBlock) -> bytes | None:
    """Return a block's own audio as far as it is known, or None."""
    if block.reread is not None:
        return block.reread.chosen[block.lead * FRAMES_PER_SECTOR :].tobytes()

    read = next((read for read in block.reads if read is not None), None)
    if read is None:
        return None
    return read.pcm[block.lead * SECTOR_BYTES :]


def extended(known: bytes, audio: bytes | None) -> bytes:
    """Append a block's audio to the audio known before it.

    Only as much is kept as a displaced read is looked for in. Audio that is
    not known breaks the chain of positions.
    """
    if audio is None:
        return b""
    return (known + audio)[-RECENT_SECTORS * SECTOR_BYTES :]


def trimmed(read: ReadBlock, sectors: int) -> ReadBlock:
    """Drop the first sectors of a read, such as those it repeated."""
    if not sectors:
        return read

    c2_masks = read.c2_masks
    if c2_masks is not None:
        c2_masks = c2_masks[sectors * FRAMES_PER_SECTOR :]
    return replace(
        read,
        start=SectorAddress(read.start + sectors),
        pcm=read.pcm[sectors * SECTOR_BYTES :],
        c2_masks=c2_masks,
    )


def marked_ranges(
    marked: NDArray[np.bool_], origin: SampleFramePosition
) -> list[SampleRange]:
    """Turn a per-frame mask into disc frame ranges."""
    edges = np.flatnonzero(np.diff(np.concatenate(([False], marked, [False]))))
    return [
        SampleRange(
            SampleFramePosition(origin + int(begin)),
            SampleFramePosition(origin + int(end)),
        )
        for begin, end in zip(edges[::2], edges[1::2], strict=True)
    ]
