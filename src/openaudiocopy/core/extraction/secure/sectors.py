"""Read a block the drive cannot read whole, one sector at a time.

A command fails as a whole when one of its sectors cannot be read. Sector by
sector, only those sectors are lost. Each sector is read and reread like a
block of its own, with no sectors repeated before it: a command that also
covered a damaged neighbour would fail again.

Three sectors in a row that cannot be read end the attempt. The damage is
then no single sector, and reading on would spend the drive's timeout on
every sector that is left.
"""

from collections import deque
from dataclasses import dataclass

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.recovery import SecureSettings
from openaudiocopy.core.models.units import (
    SECTOR_BYTES,
    SampleRange,
    SectorAddress,
    SectorCount,
    sector_position,
)

from .blocks import (
    OVERLAP_SECTORS,
    UNREADABLE_READS,
    Findings,
    SweptBlock,
    agreed,
)
from .commands import Commands, Tally
from .reporting import Reporter
from .rereads import Rereads, Surroundings


@dataclass(frozen=True, slots=True)
class SectorAudio:
    """A block's audio as read one sector at a time."""

    pcm: bytes
    confirmed_tail: bool
    commands: int
    first_command: int
    # Of those commands, the ones that failed.
    read_errors: int
    # Frames delivered as suspicious: sectors left open or never read.
    open_frames: int


def read_by_sector(
    start: SectorAddress,
    count: SectorCount,
    *,
    commands: Commands,
    rereads: Rereads,
    reporter: Reporter,
    findings: Findings,
    settings: SecureSettings,
    position_tail: bytes,
    tail_source: SampleRange | None,
    cancel: CancellationToken,
) -> SectorAudio:
    """Read and settle each sector of a block; see the module description.

    `position_tail` and `tail_source` are the audio and the block the reader
    delivered last.
    """
    tally = Tally()
    sectors = [
        SweptBlock(
            start=SectorAddress(start + offset),
            count=SectorCount(1),
            lead=SectorCount(0),
        )
        for offset in range(count)
    ]
    _read_sectors(sectors, commands, settings, tally, cancel)
    unread = count - len(sectors)
    suspicious_at_start = len(findings.suspicious)
    if unread:
        given_up = SectorAddress(start + len(sectors))
        findings.suspicious.append(
            SampleRange(
                sector_position(given_up), sector_position(SectorAddress(start + count))
            )
        )

    # The sectors take the place of the sweep while they are settled, so that
    # damaged ones are reread together. Displaced reads are not measured here:
    # the audio known before them ends at the block.
    queue = deque(sectors)
    around = Surroundings(
        ahead=queue, recent=b"", position_tail=position_tail, tail_source=tail_source
    )
    parts = []
    settled = []
    while queue:
        sector = queue.popleft()
        source = SampleRange(
            sector_position(sector.start),
            sector_position(SectorAddress(sector.start + 1)),
        )
        pcm = agreed(sector.reads, b"", use_c2=settings.use_c2)
        confirmed = True
        if pcm is None:
            # Say that the sector is about to be reread, as a block does, so
            # that the drive can be slowed down for it.
            reporter.observation(
                source,
                first_command=sector.first_command,
                attempt=settings.clean_reads,
                rounds=0,
                read_errors=sector.read_errors,
                open_frames=source.frames,
                settled=False,
            )
            reread = rereads.reread(
                sector, SectorCount(0), source, b"", around, cancel, tally
            )
            pcm = reread.pcm
            confirmed = reread.confirmed_tail
        parts.append(pcm)
        settled.append(confirmed)

    return SectorAudio(
        pcm=b"".join(parts) + bytes(unread * SECTOR_BYTES),
        confirmed_tail=not unread and all(settled[-OVERLAP_SECTORS:]),
        commands=tally.commands,
        first_command=tally.first_command,
        read_errors=tally.errors,
        open_frames=sum(
            item.frames for item in findings.suspicious[suspicious_at_start:]
        ),
    )


def _read_sectors(
    sectors: list[SweptBlock],
    commands: Commands,
    settings: SecureSettings,
    tally: Tally,
    cancel: CancellationToken,
) -> None:
    """Make each sector's ordinary reads, dropping the sectors given up."""
    for _ in range(settings.clean_reads):
        failed_in_a_row = 0
        for index, sector in enumerate(sectors):
            issued = Tally()
            sector.reads.append(
                commands.issue(sector.start, sector.count, cancel, issued)
            )
            tally.add(issued)
            if not sector.first_command:
                sector.first_command = issued.first_command
            sector.commands += 1
            sector.read_errors += issued.errors

            failed_in_a_row = failed_in_a_row + 1 if issued.errors else 0
            if failed_in_a_row == UNREADABLE_READS:
                # Nothing from the first of them on is read any further.
                del sectors[index + 1 - UNREADABLE_READS :]
                break
