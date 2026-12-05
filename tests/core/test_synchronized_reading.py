"""Fast mode's synchronized reader without a disc: the timing-problem path."""

import random
from typing import cast

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import ReadBlock, ReadSession
from openaudiocopy.core.extraction.secure.alignment import (
    ALIGNMENT_ATTEMPTS as ATTEMPTS,
)
from openaudiocopy.core.extraction.synchronized import (
    BLOCK_SECTORS,
    SynchronizedReader,
)
from openaudiocopy.core.models.disc import DiscLayout, DriveInfo
from openaudiocopy.core.models.units import (
    SECTOR_BYTES,
    SampleFramePosition,
    SampleRange,
    SectorAddress,
    SectorCount,
    sector_position,
)

DRIVE = DriveInfo("test", "Test drive", True, max_read_sectors=SectorCount(64))


class _Layout:
    media_id = "disc"


class NoisyDrive:
    """Every command returns new noise: no read ever repeats another."""

    def __init__(self) -> None:
        self.layout = cast(DiscLayout, _Layout())
        self.commands: list[tuple[int, int]] = []
        self._random = random.Random(7)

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
        pcm = self._random.randbytes(count * SECTOR_BYTES)
        return ReadBlock("disc", start, pcm, fresh=True)


def test_a_block_that_never_lines_up_is_a_timing_problem() -> None:
    drive = NoisyDrive()
    available = SampleRange(SampleFramePosition(0), sector_position(SectorAddress(100)))
    reader = SynchronizedReader(cast(ReadSession, drive), DRIVE, available)

    block = reader.read(
        SectorAddress(0), SectorCount(2 * BLOCK_SECTORS), CancellationToken()
    )
    assert len(block.pcm) == 2 * BLOCK_SECTORS * SECTOR_BYTES

    # The first block has nothing before it and is taken where it was read.
    # The second is tried three times, then placed at its nearest match.
    assert len(drive.commands) == 1 + ATTEMPTS
    report = reader.report
    assert report.out_of_step_ranges == (
        SampleRange(
            sector_position(SectorAddress(BLOCK_SECTORS)),
            sector_position(SectorAddress(2 * BLOCK_SECTORS)),
        ),
    )
    assert report.alignment is not None
    assert report.alignment.unmatched_reads == ATTEMPTS
