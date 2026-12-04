"""Read audio so that every delivered frame was seen more than once.

A block is delivered after one C2-clean read, or two identical reads, that
continue the audio delivered before it. Any other outcome starts rereading in
rounds of sixteen commands. Each round votes on the frames that are still
open. When the rounds are spent, the open frames keep the last vote's values
and are reported as suspicious. The reader never withholds audio.

The ordinary reads are made in sweeps: a stretch of blocks is read once from
end to end, then again. On a drive that caches audio the stretch is long
enough to push its own beginning out of the cache, so the second reading is a
new one without any reads spent on clearing.

On a drive without accurate stream every command also reads guard sectors,
and its audio is aligned to audio whose position is known: the audio before
the block, or a position taken from trial reads where there is none.
"""

from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field, replace

import numpy as np
from numpy.typing import NDArray

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import (
    CachePreparationError,
    DeviceError,
    DeviceErrorCode,
    ReadBlock,
    ReadSession,
)
from openaudiocopy.core.extraction.sequential import (
    ShortReadError,
    retryable_read_failure,
    validate_read,
)
from openaudiocopy.core.models.disc import DiscLayout, DriveInfo
from openaudiocopy.core.models.measurements import ReadEffort
from openaudiocopy.core.models.recovery import (
    RECOVERY_ROUND,
    DisplacedReads,
    PositionSource,
    ReadAlignment,
    ReadObservation,
    RecoveryPhase,
    RecoveryProgress,
    RecoveryReport,
    RecoveryStatus,
    SecureSettings,
    StartSynchronisation,
)
from openaudiocopy.core.models.units import (
    FRAME_BYTES,
    FRAMES_PER_SECTOR,
    SECTOR_BYTES,
    SampleFramePosition,
    SampleRange,
    SectorAddress,
    SectorCount,
    sector_position,
)

from .alignment import (
    GUARD_SECTORS,
    POSITION_GUARD_SECTORS,
    POSITION_TRIALS,
    Alignment,
    audio_from,
    holds_position,
    locate,
    position_probe,
    start_position,
)
from .displacement import displacement_frames
from .vote import select_audio

# Each command repeats the end of the preceding block. Audio that does not
# continue it came from another position, however often the drive repeats it.
OVERLAP_SECTORS = 2
# Damage is reread, and at worst reported, a whole block at a time.
BLOCK_SECTORS = 20
# A displaced read is looked for this far back: two turns of the disc at its
# outer edge.
RECENT_SECTORS = 48
# A drive can spend seconds on a read before it reports failure. After this
# many failures in a row, a block is left alone for the rest of the round.
UNREADABLE_READS = 3
# After this many failed commands, a sweep's ordinary reads are reported
# before the sweep goes on, so that the drive can be slowed down for the
# rest of it. A single failure is often a stray one.
SWEEP_FAILURES = 2
# Sectors an aligned command may read beside its block and the repeated ones.
ALIGNED_GUARD_ROOM = GUARD_SECTORS + POSITION_GUARD_SECTORS
# A command whose audio does not hold dependable known audio exactly is
# issued this often before its nearest match is accepted.
ALIGNMENT_ATTEMPTS = 3
# Delivered audio kept for the reader of a later pass. A pass can begin one
# sector before the pass before it ended: a sample offset divides that sector
# between two tracks.
HANDED_SECTORS = OVERLAP_SECTORS + 1


@dataclass(frozen=True, slots=True)
class DeliveredTail:
    """The audio a reader delivered last, for the reader of a later pass."""

    # The sector after it.
    end: SectorAddress
    pcm: bytes
    # Its last sectors are confirmed, so the audio after them can be compared
    # with them.
    confirmed: bool


@dataclass(frozen=True, slots=True)
class TakenPosition:
    """A position a reader took from trial reads, for the readers of later passes.

    A later pass that needs a position for the same sectors aligns its
    commands to this audio instead of taking its own. Both passes then
    deliver the same samples, where two means of trial reads could lie a few
    frames apart.
    """

    # The sectors the trial reads read.
    first: SectorAddress
    count: SectorCount
    # The audio at the position from `first` on, and the byte of it from which
    # it is looked for in a command.
    pcm: bytes
    search_from: int
    synchronisation: StartSynchronisation


@dataclass(frozen=True, slots=True)
class _Reference:
    """Audio at a known position, by which a command's audio is aligned."""

    # The sector at which `pcm` begins.
    sector: SectorAddress
    pcm: bytes
    # The byte of `pcm` from which it is looked for. What lies before it only
    # restores the beginning of a command that began late.
    search_from: int = 0
    # Confirmed audio, or a position taken from trial reads. A command that
    # does not hold it exactly is worth repeating.
    dependable: bool = True

    @property
    def end(self) -> int:
        return self.sector + len(self.pcm) // SECTOR_BYTES


@dataclass(slots=True)
class _Statistics:
    read_commands: int = 0
    read_errors: int = 0
    # Read errors in which the cache could not be cleared, so the audio
    # command itself was never issued.
    clearing_failures: int = 0
    nonfresh_reads: int = 0
    c2_marked_frames: int = 0
    reread: list[SampleRange] = field(default_factory=list)
    suspicious: list[SampleRange] = field(default_factory=list)
    displaced: list[DisplacedReads] = field(default_factory=list)
    # What aligning the commands found; see ReadAlignment.
    shifted_reads: int = 0
    minimum_shift_frames: int = 0
    maximum_shift_frames: int = 0
    unmatched_reads: int = 0
    incomplete_reads: int = 0
    synchronisations: list[StartSynchronisation] = field(default_factory=list)
    out_of_step: list[SampleRange] = field(default_factory=list)


@dataclass(slots=True)
class _SweptBlock:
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
    reread: _Reread | None = None
    # The position trial reads gave its audio when no usable audio preceded it.
    position: _Reference | None = None
    # Its audio shows no position, so its commands are not aligned.
    unplaced: bool = False


@dataclass(slots=True)
class _Reread:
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


@dataclass(frozen=True, slots=True)
class _SectorAudio:
    """A block's audio as read one sector at a time."""

    pcm: bytes
    confirmed_tail: bool
    commands: int
    first_command: int
    # Of those commands, the ones that failed.
    read_errors: int
    # Frames delivered as suspicious: sectors left open or never read.
    open_frames: int


@dataclass(slots=True)
class _SweepFailures:
    """Commands of a sweep's ordinary reads that the drive itself failed."""

    # The first command since the sweep began or was last reported.
    first_command: int
    total: int = 0
    # Failed since then, and the blocks they belong to.
    recent: int = 0
    blocks: list[_SweptBlock] = field(default_factory=list)
    reported: bool = False

    def note(self, block: _SweptBlock, failed: int) -> None:
        self.total += failed
        self.recent += failed
        if not any(item is block for item in self.blocks):
            self.blocks.append(block)

    @property
    def open_frames(self) -> int:
        return sum(block.count * FRAMES_PER_SECTOR for block in self.blocks)

    def restart(self, first_command: int) -> None:
        self.first_command = first_command
        self.recent = 0
        self.blocks.clear()
        self.reported = True


@dataclass(frozen=True, slots=True)
class _RereadAudio:
    pcm: bytes
    # The audio continues what was delivered before it.
    in_step: bool
    # Its last sectors are confirmed, so the next block can be compared with them.
    confirmed_tail: bool


class SecureReader:
    def __init__(
        self,
        session: ReadSession,
        drive: DriveInfo,
        available: SampleRange,
        settings: SecureSettings,
        progress: Callable[[RecoveryProgress], None] | None = None,
        *,
        effort: Callable[[ReadEffort], None] | None = None,
        observe: Callable[[ReadObservation], bool] | None = None,
        block_sectors: SectorCount | None = None,
        planned: SampleRange | None = None,
        earlier: tuple[DeliveredTail, ...] = (),
        earlier_positions: tuple[TakenPosition, ...] = (),
    ) -> None:
        """Prepare to read within `available`.

        `planned` is the audio the caller is going to ask for. A sweep reads
        ahead no farther than that; without it, no farther than one call.
        `observe` returns whether it changed the drive's speed. `earlier` is
        what readers of earlier passes delivered last, oldest first. Aligned
        reading goes on from it where it ends at the sector a read begins.
        `earlier_positions` are positions readers of earlier passes took.
        Aligned reading uses one again where it needs a position for the same
        sectors.
        """
        if not drive.supports_fresh_reads:
            raise DeviceError(
                DeviceErrorCode.UNSUPPORTED,
                "Secure reading needs confirmed cache handling for this drive",
            )
        if settings.use_c2 and not drive.supports_c2:
            raise DeviceError(
                DeviceErrorCode.UNSUPPORTED,
                "This source does not provide C2 information",
            )
        if drive.requires_cache_bypass and not settings.bypass_cache:
            raise DeviceError(
                DeviceErrorCode.UNSUPPORTED,
                "Secure extraction on this drive requires cache displacement",
            )
        if (
            available.start % FRAMES_PER_SECTOR
            or available.end % FRAMES_PER_SECTOR
            or not available.frames
        ):
            raise ValueError(
                "Secure reading requires a nonempty sector-aligned audio region"
            )
        if block_sectors is not None and block_sectors < 1:
            raise ValueError("Secure block size must be positive")
        if settings.align_reads and settings.use_c2:
            raise ValueError("Aligned reads cannot be combined with C2 information")
        if settings.align_reads and (
            drive.max_read_sectors <= OVERLAP_SECTORS + ALIGNED_GUARD_ROOM
        ):
            raise DeviceError(
                DeviceErrorCode.UNSUPPORTED,
                "Aligned reading needs longer commands than this drive accepts",
            )

        self._session = session
        self._drive = drive
        self._layout = session.layout
        self._available = available
        self._settings = settings
        self._progress = progress
        self._effort = effort
        self._observe = observe

        # The ordinary reads are aligned on a drive without accurate stream.
        self._align_sweeps = settings.align_reads
        # Exact Audio Copy aligns its rereads on every drive. Setting this
        # alone would do the same here.
        self._align_rereads = settings.align_reads
        self._guard_room = ALIGNED_GUARD_ROOM if self._align_rereads else 0

        wanted = BLOCK_SECTORS if block_sectors is None else block_sectors
        room = drive.max_read_sectors - OVERLAP_SECTORS - self._guard_room
        self._block_limit = SectorCount(max(1, min(BLOCK_SECTORS, wanted, room)))
        self._bypass_cache = settings.bypass_cache and drive.supports_cache_bypass
        self._attempt_limit = (
            settings.clean_reads + settings.quality.rounds * RECOVERY_ROUND
        )

        self._sweep_sectors = SectorCount(0)
        if self._bypass_cache and not settings.block_by_block:
            # A sweep ends where a block ends, or its last block would not be
            # the one the caller asks for next.
            blocks = -(-drive.fresh_sweep_sectors // self._block_limit)
            self._sweep_sectors = SectorCount(blocks * self._block_limit)
        self._planned_end: SectorAddress | None = None
        if planned is not None:
            last_frame = min(planned.end, available.end)
            self._planned_end = SectorAddress(-(-last_frame // FRAMES_PER_SECTOR))
        # Blocks already read by the current sweep and not yet delivered.
        self._swept: deque[_SweptBlock] = deque()

        self._statistics = _Statistics()
        # The audio delivered last, at most OVERLAP_SECTORS of it, and where it ends.
        self._tail = b""
        self._tail_end: SectorAddress | None = None
        self._tail_source: SampleRange | None = None
        # The audio delivered last whatever its state, at most HANDED_SECTORS
        # of it. Commands are aligned to its end even when it is suspicious.
        self._position_tail = b""
        self._earlier = earlier
        self._earlier_positions = {
            position.first: position for position in earlier_positions
        }
        # Positions this reader took from its own trial reads.
        self._taken_positions: list[TakenPosition] = []
        # Delivered audio ending there, kept while it lies where it was addressed.
        self._recent = b""
        # Commands issued before the latest speed change.
        self._speed_changed_at = 0

    @property
    def layout(self) -> DiscLayout:
        return self._layout

    @property
    def delivery_limit(self) -> SectorCount:
        return self._block_limit

    @property
    def delivered_tail(self) -> DeliveredTail | None:
        """The audio delivered last, for the reader of a later pass."""
        if self._tail_end is None or not self._position_tail:
            return None

        return DeliveredTail(
            end=self._tail_end,
            pcm=self._position_tail,
            confirmed=len(self._tail) == OVERLAP_SECTORS * SECTOR_BYTES,
        )

    @property
    def taken_positions(self) -> tuple[TakenPosition, ...]:
        """The positions this reader took from trial reads, for later passes."""
        return tuple(self._taken_positions)

    @property
    def report(self) -> RecoveryReport:
        statistics = self._statistics

        if not statistics.read_commands:
            status = RecoveryStatus.NOT_RUN
        elif statistics.suspicious:
            status = RecoveryStatus.SUSPICIOUS
        elif statistics.reread:
            status = RecoveryStatus.RECOVERED
        elif self._settings.use_c2:
            status = RecoveryStatus.C2_CLEAN
        else:
            status = RecoveryStatus.CONSISTENT

        return RecoveryReport(
            status=status,
            read_commands=statistics.read_commands,
            read_errors=statistics.read_errors,
            nonfresh_reads=statistics.nonfresh_reads,
            c2_marked_frames=statistics.c2_marked_frames,
            reread_ranges=_merged(statistics.reread),
            suspicious_ranges=_merged(statistics.suspicious),
            out_of_step_ranges=_merged(statistics.out_of_step),
            displaced_reads=tuple(statistics.displaced),
            alignment=self._alignment_report(),
        )

    def _alignment_report(self) -> ReadAlignment | None:
        if not self._align_rereads:
            return None

        statistics = self._statistics
        return ReadAlignment(
            shifted_reads=statistics.shifted_reads,
            minimum_shift_frames=statistics.minimum_shift_frames,
            maximum_shift_frames=statistics.maximum_shift_frames,
            unmatched_reads=statistics.unmatched_reads,
            incomplete_reads=statistics.incomplete_reads,
            synchronisations=tuple(statistics.synchronisations),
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
        if bypass_cache or c2:
            raise ValueError("Raw device features are configured on the secure reader")
        if (
            count <= 0
            or start * FRAMES_PER_SECTOR < self._available.start
            or (start + count) * FRAMES_PER_SECTOR > self._available.end
        ):
            raise DeviceError(
                DeviceErrorCode.OUT_OF_RANGE, "Secure read exceeds available audio"
            )

        if self._tail_end != start:
            self._tail = b""
            self._tail_source = None
            self._position_tail = b""
            self._recent = b""
            self._swept.clear()
            if self._align_sweeps:
                self._continue_earlier_pass(start)

        parts = []
        position = start
        end = start + count
        while position < end:
            size = SectorCount(min(self._block_limit, end - position))
            parts.append(self._read_block(position, size, SectorAddress(end), cancel))
            position = SectorAddress(position + size)

        return ReadBlock(self._layout.media_id, start, b"".join(parts))

    def _continue_earlier_pass(self, start: SectorAddress) -> None:
        """Go on from the audio an earlier pass delivered up to a sector.

        Its commands then are aligned to that audio, so both passes place
        their audio alike without a position taken from trial reads.
        """
        for tail in reversed(self._earlier):
            beyond = (tail.end - start) * SECTOR_BYTES
            if not 0 <= beyond < len(tail.pcm):
                continue

            before = tail.pcm[: len(tail.pcm) - beyond]
            before = before[-OVERLAP_SECTORS * SECTOR_BYTES :]
            if not holds_position(before):
                continue

            self._position_tail = before
            if tail.confirmed and not beyond:
                self._tail = before
            self._statistics.synchronisations.append(
                StartSynchronisation(sector=start, source=PositionSource.EARLIER_AUDIO)
            )
            return

    def _read_block(
        self,
        start: SectorAddress,
        count: SectorCount,
        call_end: SectorAddress,
        cancel: CancellationToken,
    ) -> bytes:
        swept = self._swept_block(start, count, call_end, cancel)
        lead = SectorCount(min(swept.lead, len(self._tail) // SECTOR_BYTES))
        reads = swept.reads
        if lead < swept.lead:
            # The block before ended without confirmed audio to compare with.
            reads = [_without_lead(read, swept.lead - lead) for read in reads]

        preceding = self._tail[len(self._tail) - lead * SECTOR_BYTES :]
        source = SampleRange(
            sector_position(start), sector_position(SectorAddress(start + count))
        )
        split_commands = 0

        try:
            pcm = self._agreed(reads, preceding)
            # A block reread ahead is not about to be reread as its ordinary
            # reads suggest. It reports what those rounds left instead.
            reread_ahead = swept.reread is not None and swept.reread.rounds > 0
            if pcm is not None or not reread_ahead:
                self._report_observation(
                    source,
                    first_command=swept.first_command,
                    attempt=self._settings.clean_reads,
                    rounds=0,
                    read_errors=swept.read_errors,
                    open_frames=0 if pcm is not None else source.frames,
                    settled=pcm is not None,
                )

            in_step = True
            confirmed_tail = True
            sectors: _SectorAudio | None = None
            if pcm is None and self._splits_at_once(swept):
                # The same command would fail again. Its sectors are read
                # one at a time straight away.
                self._statistics.reread.append(source)
                sectors = self._read_by_sector(start, count, cancel)
                confirmed_tail = sectors.confirmed_tail
                split_commands = sectors.commands
                pcm = preceding + sectors.pcm
            elif pcm is None:
                marked = len(self._statistics.suspicious)
                reread = self._reread(swept, lead, source, preceding, cancel)
                pcm = reread.pcm
                in_step = reread.in_step
                confirmed_tail = reread.confirmed_tail

                state = swept.reread
                unreadable = state is not None and state.unreadable and count > 1
                if unreadable and not self._align_sweeps:
                    # What the block was reported for is found out sector by
                    # sector instead.
                    del self._statistics.suspicious[marked:]
                    sectors = self._read_by_sector(start, count, cancel)
                    confirmed_tail = sectors.confirmed_tail
                    split_commands = sectors.commands
                    pcm = pcm[: lead * SECTOR_BYTES] + sectors.pcm

            if sectors is not None:
                self._report_sector_outcome(source, swept, sectors)
        finally:
            # A cancelled block still accounts for the commands it issued.
            if self._effort is not None:
                # The ordinary reads were made during the sweep, and rereads
                # may have been made while an earlier block was reread.
                # Taking a position only sets the reading up. Like Exact Audio
                # Copy's Track quality, the measure leaves such reads out.
                commands = swept.commands - swept.position_commands
                if swept.reread is not None:
                    commands += swept.reread.commands
                # Each command of a block read by sector asks for one sector.
                total = self._command_sectors(swept, lead)
                self._effort(
                    ReadEffort(
                        source=source,
                        baseline_sectors=self._settings.clean_reads * total,
                        requested_sectors=commands * total + split_commands,
                    )
                )

        delivered = pcm[lead * SECTOR_BYTES :]
        self._tail_end = SectorAddress(start + count)
        self._tail_source = source
        self._position_tail = (self._position_tail + delivered)[
            -HANDED_SECTORS * SECTOR_BYTES :
        ]
        if in_step and confirmed_tail:
            self._tail = (self._tail + delivered)[-OVERLAP_SECTORS * SECTOR_BYTES :]
        else:
            # Suspicious audio cannot show whether the next block continues it.
            self._tail = b""
        if in_step:
            self._recent = (self._recent + delivered)[-RECENT_SECTORS * SECTOR_BYTES :]
        else:
            self._recent = b""
        return delivered

    def _command_sectors(self, block: _SweptBlock, lead: SectorCount) -> SectorCount:
        """Return the sectors one command of a block asks for."""
        if not self._align_sweeps:
            return SectorCount(block.count + lead)

        first = SectorAddress(block.start - block.lead)
        total = SectorCount(block.count + block.lead)
        return self._window(first, total, GUARD_SECTORS)[1]

    def _splits_at_once(self, block: _SweptBlock) -> bool:
        """Tell whether a block is read by sector without being reread first.

        Aligned reading never splits a block: a sector on its own has no
        audio before it to be aligned to.
        """
        return not self._align_sweeps and _failed_outright(block)

    def _read_by_sector(
        self, start: SectorAddress, count: SectorCount, cancel: CancellationToken
    ) -> _SectorAudio:
        """Read a block the drive could not read whole, one sector at a time.

        A command fails as a whole when one of its sectors cannot be read.
        Sector by sector, only those sectors are lost. Each sector is read
        and reread like a block of its own, with no sectors repeated before
        it: a command that also covered a damaged neighbour would fail again.

        Three sectors in a row that cannot be read end the attempt. The
        damage is then no single sector, and reading on would spend the
        drive's timeout on every sector that is left.
        """
        commands_before = self._statistics.read_commands
        errors_at_start = self._statistics.read_errors
        suspicious_at_start = len(self._statistics.suspicious)
        sectors = [
            _SweptBlock(
                start=SectorAddress(start + offset),
                count=SectorCount(1),
                lead=SectorCount(0),
            )
            for offset in range(count)
        ]
        for _ in range(self._settings.clean_reads):
            failed_in_a_row = 0
            for index, sector in enumerate(sectors):
                if not sector.reads:
                    sector.first_command = self._statistics.read_commands + 1
                errors_before = self._statistics.read_errors
                sector.reads.append(self._acquire(sector.start, sector.count, cancel))
                sector.commands += 1
                failed = self._statistics.read_errors - errors_before
                sector.read_errors += failed

                failed_in_a_row = failed_in_a_row + 1 if failed else 0
                if failed_in_a_row == UNREADABLE_READS:
                    # Nothing from the first of them on is read any further.
                    del sectors[index + 1 - UNREADABLE_READS :]
                    break

        unread = count - len(sectors)
        if unread:
            given_up = SectorAddress(start + len(sectors))
            self._statistics.suspicious.append(
                SampleRange(
                    sector_position(given_up),
                    sector_position(SectorAddress(start + count)),
                )
            )

        # The sectors take the place of the sweep while they are settled, so
        # that damaged ones are reread together. Displaced reads are not
        # measured here: the audio known before them ends at the block.
        ahead, recent = self._swept, self._recent
        self._swept, self._recent = deque(sectors), b""
        parts = []
        settled = []
        try:
            while self._swept:
                sector = self._swept.popleft()
                source = SampleRange(
                    sector_position(sector.start),
                    sector_position(SectorAddress(sector.start + 1)),
                )
                pcm = self._agreed(sector.reads, b"")
                confirmed = True
                if pcm is None:
                    # Say that the sector is about to be reread, as a block
                    # does, so that the drive can be slowed down for it.
                    self._report_observation(
                        source,
                        first_command=sector.first_command,
                        attempt=self._settings.clean_reads,
                        rounds=0,
                        read_errors=sector.read_errors,
                        open_frames=source.frames,
                        settled=False,
                    )
                    reread = self._reread(sector, SectorCount(0), source, b"", cancel)
                    pcm = reread.pcm
                    confirmed = reread.confirmed_tail
                parts.append(pcm)
                settled.append(confirmed)
        finally:
            self._swept, self._recent = ahead, recent

        return _SectorAudio(
            pcm=b"".join(parts) + bytes(unread * SECTOR_BYTES),
            confirmed_tail=not unread and all(settled[-OVERLAP_SECTORS:]),
            commands=self._statistics.read_commands - commands_before,
            first_command=commands_before + 1,
            read_errors=self._statistics.read_errors - errors_at_start,
            open_frames=sum(
                item.frames
                for item in self._statistics.suspicious[suspicious_at_start:]
            ),
        )

    def _report_sector_outcome(
        self, source: SampleRange, swept: _SweptBlock, sectors: _SectorAudio
    ) -> None:
        """Report a block read sector by sector, which is finished only now."""
        attempt = self._settings.clean_reads + sectors.commands
        rounds = 0
        read_errors = swept.read_errors + sectors.read_errors
        state = swept.reread
        if state is not None:
            # Rounds of the whole command came before its sectors were read.
            attempt += state.commands
            rounds = state.rounds
            read_errors += state.read_errors

        self._report_observation(
            source,
            first_command=sectors.first_command,
            attempt=attempt,
            rounds=rounds,
            read_errors=read_errors,
            open_frames=sectors.open_frames,
            settled=True,
        )

    def _swept_block(
        self,
        start: SectorAddress,
        count: SectorCount,
        call_end: SectorAddress,
        cancel: CancellationToken,
    ) -> _SweptBlock:
        """Return a block's ordinary reads, sweeping ahead when none are held."""
        if self._swept:
            ahead = self._swept[0]
            if (ahead.start, ahead.count) != (start, count):
                # The caller did not go on as the sweep expected.
                self._swept.clear()

        if not self._swept:
            self._swept.extend(self._sweep(start, count, call_end, cancel))
        return self._swept.popleft()

    def _sweep(
        self,
        start: SectorAddress,
        count: SectorCount,
        call_end: SectorAddress,
        cancel: CancellationToken,
    ) -> list[_SweptBlock]:
        """Read the blocks ahead, once from first to last for each ordinary read."""
        end = self._sweep_end(start, call_end)
        blocks = []
        position = start
        size = count
        tail = self._position_tail if self._align_sweeps else self._tail
        tail_sectors = min(OVERLAP_SECTORS, len(tail) // SECTOR_BYTES)

        while position < end:
            room = self._drive.max_read_sectors - size - self._guard_room
            lead = SectorCount(max(0, min(tail_sectors, room)))
            blocks.append(_SweptBlock(start=position, count=size, lead=lead))

            # Each command repeats the end of the block that precedes it.
            tail_sectors = min(OVERLAP_SECTORS, tail_sectors + size)
            position = SectorAddress(position + size)
            size = SectorCount(min(self._block_limit, end - position))

        source = SampleRange(
            sector_position(start), sector_position(SectorAddress(end))
        )
        planned = self._settings.clean_reads * len(blocks)
        commands_before = self._statistics.read_commands
        failures = _SweepFailures(first_command=commands_before + 1)

        for _ in range(self._settings.clean_reads):
            preceding: _SweptBlock | None = None
            for block in blocks:
                if not block.reads:
                    block.first_command = self._statistics.read_commands + 1
                issued_before = self._statistics.read_commands
                errors_before = self._statistics.read_errors
                clearing_before = self._statistics.clearing_failures
                read = self._ordinary_read(block, preceding, cancel)
                preceding = block
                block.commands += self._statistics.read_commands - issued_before
                errors = self._statistics.read_errors - errors_before
                failed = errors - (self._statistics.clearing_failures - clearing_before)
                block.read_errors += errors
                block.failed_commands += failed

                if read is not None and block.reads:
                    earlier = block.reads[0]
                    if earlier is not None and earlier.pcm == read.pcm:
                        # Hold one copy of audio that both readings agree on.
                        read = replace(read, pcm=earlier.pcm)
                block.reads.append(read)

                if failed:
                    failures.note(block, failed)
                issued = self._statistics.read_commands - commands_before
                if failures.recent >= SWEEP_FAILURES and issued < planned:
                    self._report_sweep(source, failures, issued, planned, settled=False)
                    failures.restart(self._statistics.read_commands + 1)

        if failures.reported and failures.first_command <= (
            self._statistics.read_commands
        ):
            # What the reads after the last report found.
            self._report_sweep(source, failures, planned, planned, settled=True)
        return blocks

    def _ordinary_read(
        self,
        block: _SweptBlock,
        preceding: _SweptBlock | None,
        cancel: CancellationToken,
    ) -> ReadBlock | None:
        """Make one ordinary read of a block during a sweep.

        `preceding` is the block the sweep read just before it, if any.
        """
        first = SectorAddress(block.start - block.lead)
        total = SectorCount(block.count + block.lead)
        if not self._align_sweeps or block.unplaced:
            return self._acquire(first, total, cancel)

        # A position an earlier pass took serves every pass of the block.
        reference = block.position
        if reference is None:
            reference = self._chained_reference(block, preceding)
        if reference is None:
            first_read = self._take_position(block, cancel)
            reference = block.position
            if reference is None:
                # The block needs no position, or the read failed. Either
                # way it was this pass's read of the block.
                return first_read

        return self._acquire_aligned(first, total, reference, cancel)

    def _chained_reference(
        self, block: _SweptBlock, preceding: _SweptBlock | None
    ) -> _Reference | None:
        """Return the audio before a block that a sweep's command is aligned by.

        For the first block that is the audio delivered last. For every other
        block it is the end of the same pass's read of the block before, so
        each pass places its audio on its own, as the two readings of Exact
        Audio Copy do. None when that audio is missing or shows no position.
        """
        size = block.lead * SECTOR_BYTES
        if not size:
            return None

        if preceding is None:
            tail = self._position_tail[-size:]
            dependable = len(self._tail) >= size
        else:
            read = None
            if len(preceding.reads) > len(block.reads):
                read = preceding.reads[len(block.reads)]
            if read is None:
                read = next(
                    (item for item in preceding.reads if item is not None), None
                )
            if read is None:
                return None
            tail = read.pcm[-size:]
            dependable = True

        if len(tail) != size or not holds_position(tail):
            return None
        return _Reference(
            sector=SectorAddress(block.start - block.lead),
            pcm=tail,
            dependable=dependable,
        )

    def _take_position(
        self, block: _SweptBlock, cancel: CancellationToken
    ) -> ReadBlock | None:
        """Settle where a block's audio lies when no usable audio precedes it.

        One read of the block is compared with trial reads of the same
        sectors, and the mean of where they began is taken as the position.

        A position an earlier pass took for the same sectors is used again
        without any read.

        Returns that first read when the block gets no position: its audio
        changes nowhere that a shifted read would show, so it is compared as
        it was read, or the read failed.
        """
        first = SectorAddress(block.start - block.lead)
        total = SectorCount(block.count + block.lead)
        window_first, window_total = self._window(first, total, POSITION_GUARD_SECTORS)

        earlier = self._earlier_positions.get(window_first)
        if earlier is not None and earlier.count == window_total:
            block.position = _Reference(
                sector=window_first,
                pcm=earlier.pcm,
                search_from=earlier.search_from,
            )
            self._statistics.synchronisations.append(
                replace(earlier.synchronisation, source=PositionSource.EARLIER_POSITION)
            )
            return None

        commands_before = self._statistics.read_commands
        first_read = self._acquire(window_first, window_total, cancel)
        if first_read is None:
            return None

        probe = position_probe(first_read.pcm)
        if probe is None:
            block.unplaced = True
            lead_bytes = (first - window_first) * SECTOR_BYTES
            return replace(
                first_read,
                start=first,
                pcm=first_read.pcm[lead_bytes : lead_bytes + total * SECTOR_BYTES],
            )

        trials = []
        for _ in range(POSITION_TRIALS):
            trial = self._acquire(window_first, window_total, cancel)
            trials.append(None if trial is None else trial.pcm)
        block.position_commands += self._statistics.read_commands - commands_before

        position = start_position(first_read.pcm, trials, probe)
        block.position = _Reference(
            sector=window_first,
            pcm=position.pcm[: probe.stop],
            search_from=probe.start,
        )
        synchronisation = StartSynchronisation(
            sector=window_first + probe.start // SECTOR_BYTES,
            trial_offsets=position.trial_offsets,
            offset_frames=position.offset_frames,
        )
        self._statistics.synchronisations.append(synchronisation)
        self._taken_positions.append(
            TakenPosition(
                first=window_first,
                count=window_total,
                pcm=block.position.pcm,
                search_from=probe.start,
                synchronisation=synchronisation,
            )
        )
        return None

    def _window(
        self, first: SectorAddress, total: SectorCount, after: int
    ) -> tuple[SectorAddress, SectorCount]:
        """Return the sectors an aligned command reads around its audio.

        `after` is how many sectors it reads beyond that audio where the
        readable audio allows.
        """
        lower = self._available.start // FRAMES_PER_SECTOR
        upper = self._available.end // FRAMES_PER_SECTOR
        begin = max(lower, first - GUARD_SECTORS)
        end = min(upper, first + total + after)
        return SectorAddress(begin), SectorCount(end - begin)

    def _acquire_aligned(
        self,
        first: SectorAddress,
        total: SectorCount,
        reference: _Reference,
        cancel: CancellationToken,
    ) -> ReadBlock | None:
        """Issue a command with guard sectors and return the audio at its address.

        A command that does not hold dependable known audio exactly is
        repeated; after ALIGNMENT_ATTEMPTS its audio is placed at the nearest
        match. A command that failed, or that began too far off to hold all
        its audio, is no read.
        """
        # The known audio must be there even when the command begins early.
        after = max(GUARD_SECTORS, reference.end + 1 - (first + total))
        window_first, window_total = self._window(first, total, after)
        attempts = ALIGNMENT_ATTEMPTS if reference.dependable else 1

        placed = None
        for _ in range(attempts):
            read = self._acquire(window_first, window_total, cancel)
            if read is None:
                return None

            found = self._locate(read, reference)
            placed = self._placed(read, first, total, reference, found)
            if placed is not None and found.exact:
                break

        return placed

    def _placed(
        self,
        read: ReadBlock,
        first: SectorAddress,
        total: SectorCount,
        reference: _Reference,
        found: Alignment,
    ) -> ReadBlock | None:
        """Cut the audio at a command's address out of what the command read."""
        begin = (first - read.start) * SECTOR_BYTES
        begin -= found.shift_frames * FRAME_BYTES
        # A command that began late lacks its first frames. They are known.
        known = reference.pcm[(first - reference.sector) * SECTOR_BYTES :]

        pcm = audio_from(read.pcm, begin, total * SECTOR_BYTES, known)
        if pcm is None:
            self._statistics.incomplete_reads += 1
            return None
        return replace(read, start=first, pcm=pcm)

    def _locate(self, read: ReadBlock, reference: _Reference) -> Alignment:
        """Find a reference in a command's audio and count what was found."""
        expected = (
            reference.sector - read.start
        ) * SECTOR_BYTES + reference.search_from
        found = locate(read.pcm, reference.pcm[reference.search_from :], expected)

        statistics = self._statistics
        if not found.exact:
            statistics.unmatched_reads += 1
        elif found.shift_frames:
            shifts = [found.shift_frames]
            if statistics.shifted_reads:
                shifts += [
                    statistics.minimum_shift_frames,
                    statistics.maximum_shift_frames,
                ]
            statistics.minimum_shift_frames = min(shifts)
            statistics.maximum_shift_frames = max(shifts)
            statistics.shifted_reads += 1

        return found

    def _report_sweep(
        self,
        source: SampleRange,
        failures: _SweepFailures,
        issued: int,
        planned: int,
        *,
        settled: bool,
    ) -> None:
        """Report a sweep's ordinary reads while its blocks wait for delivery."""
        self._report_observation(
            source,
            first_command=failures.first_command,
            attempt=issued,
            rounds=0,
            read_errors=failures.total,
            open_frames=failures.open_frames,
            settled=settled,
            limit=planned,
            sweep=True,
        )

    def _sweep_end(self, start: SectorAddress, call_end: SectorAddress) -> int:
        """Decide how far a sweep that begins at a sector reads ahead."""
        if not self._sweep_sectors:
            # Repeated reads are new without help: read block by block.
            return min(call_end, start + self._block_limit)

        horizon = call_end
        if self._planned_end is not None and start < self._planned_end:
            horizon = max(call_end, self._planned_end)

        if horizon - start < 2 * self._sweep_sectors:
            # A remainder shorter than a sweep would need the cache cleared
            # for it. Reading it with this sweep avoids that.
            return horizon
        return start + self._sweep_sectors

    def _agreed(self, reads: list[ReadBlock | None], preceding: bytes) -> bytes | None:
        """Return the audio of an ordinary pass that found no problem."""
        blocks = [read for read in reads if read is not None]
        if len(blocks) != len(reads):
            return None

        pcm = blocks[0].pcm
        if any(block.pcm != pcm for block in blocks[1:]):
            return None
        if self._settings.use_c2 and any(
            block.c2_masks is None or any(block.c2_masks) for block in blocks
        ):
            return None
        if not pcm.startswith(preceding):
            return None

        return pcm

    def _reread(
        self,
        swept: _SweptBlock,
        lead: SectorCount,
        source: SampleRange,
        preceding: bytes,
        cancel: CancellationToken,
    ) -> _RereadAudio:
        """Reread a block in rounds and return the audio of the whole command.

        Each round also rereads the damaged blocks that follow in the sweep.
        Reading them in turn puts other audio between two reads of the same
        block, so the drive's cache needs clearing once per pass, not once
        per block.
        """
        state = self._reread_state(swept)
        # A command that repeats more sectors than could be compared loses them.
        unused = (swept.lead - lead) * FRAMES_PER_SECTOR
        chosen = state.chosen[unused:]
        open_frames = state.open_frames[unused:]
        lead_frames = lead * FRAMES_PER_SECTOR
        first = SectorAddress(swept.start - lead)
        expected = np.frombuffer(preceding, dtype="<u4")
        rounds = self._settings.quality.rounds

        try:
            if state.rounds:
                # Rounds made while an earlier block was reread could not be
                # compared with the audio before this one. Out of step, they
                # settled nothing.
                state.out_of_step = not np.array_equal(chosen[:lead_frames], expected)
                if state.out_of_step:
                    open_frames[:] = True
                else:
                    open_frames[:lead_frames] = False
                # Those rounds are what the block reports first. They may
                # have left nothing to reread.
                self._report_rounds(source, swept, open_frames, lead_frames)

            while (not state.rounds or open_frames.any()) and state.rounds < rounds:
                members = [swept, *self._damaged_ahead(rounds)]
                reads = self._reread_round(members, swept, source, cancel)
                self._vote_round(members, reads, swept, lead, expected)
                self._report_rounds(source, swept, open_frames, lead_frames)
        finally:
            # An interrupted block is recorded as far as it got.
            self._record_reread(
                first, lead_frames, source, open_frames, state.out_of_step
            )
            if state.displacements:
                self._statistics.displaced.append(
                    DisplacedReads(source, tuple(state.displacements))
                )

        suspicious = bool(open_frames[lead_frames:].any())
        self._report_progress(
            source,
            state.commands,
            int(open_frames[lead_frames:].sum()),
            RecoveryPhase.SUSPICIOUS if suspicious else RecoveryPhase.RECOVERED,
        )

        tail_open = open_frames[-OVERLAP_SECTORS * FRAMES_PER_SECTOR :].any()
        return _RereadAudio(
            pcm=chosen.tobytes(),
            in_step=not state.out_of_step,
            confirmed_tail=not tail_open,
        )

    def _report_rounds(
        self,
        source: SampleRange,
        swept: _SweptBlock,
        open_frames: NDArray[np.bool_],
        lead_frames: int,
    ) -> None:
        """Report a block's state after the latest of its rounds."""
        state = swept.reread
        assert state is not None
        finished = (
            not open_frames.any() or state.rounds == self._settings.quality.rounds
        )
        self._report_observation(
            source,
            first_command=state.round_first_command,
            attempt=self._settings.clean_reads + state.commands,
            rounds=state.rounds,
            read_errors=swept.read_errors + state.read_errors,
            open_frames=int(open_frames[lead_frames:].sum()),
            settled=finished,
        )

    def _reread_state(self, swept: _SweptBlock) -> _Reread:
        if swept.reread is None:
            frame_count = (swept.count + swept.lead) * FRAMES_PER_SECTOR
            # An ordinary read is a better last resort than silence.
            received = next((read for read in swept.reads if read is not None), None)
            chosen = np.zeros(frame_count, dtype="<u4")
            if received is not None:
                chosen = np.frombuffer(received.pcm, dtype="<u4").copy()
            swept.reread = _Reread(
                chosen=chosen, open_frames=np.ones(frame_count, dtype=np.bool_)
            )
        return swept.reread

    def _damaged_ahead(self, rounds: int) -> list[_SweptBlock]:
        """Pick the swept blocks ahead that need this round of rereads too."""
        damaged = []
        for block in self._swept:
            if block.reread is None:
                # Audio that fails its ordinary reads whatever precedes it.
                # A block that no command read at all is read by sector when
                # its turn comes, not reread.
                if self._agreed(block.reads, b"") is not None:
                    continue
                if self._splits_at_once(block):
                    continue
                self._reread_state(block)
            state = block.reread
            assert state is not None
            if state.open_frames.any() and state.rounds < rounds:
                damaged.append(block)
        return damaged

    def _reread_round(
        self,
        members: list[_SweptBlock],
        current: _SweptBlock,
        source: SampleRange,
        cancel: CancellationToken,
    ) -> dict[int, list[ReadBlock]]:
        """Read every member once per pass, for the passes of one round.

        A member whose reads keep failing leaves the round early; a later
        round tries it again.
        """
        reads: dict[int, list[ReadBlock]] = {id(member): [] for member in members}
        failed_in_a_row = dict.fromkeys(reads, 0)
        for member in members:
            assert member.reread is not None
            member.reread.unreadable = False
            member.reread.round_first_command = 0

        references = self._round_references(members, current)

        for _ in range(RECOVERY_ROUND):
            for member in members:
                if failed_in_a_row[id(member)] >= UNREADABLE_READS:
                    continue

                state = member.reread
                assert state is not None
                if not state.round_first_command:
                    state.round_first_command = self._statistics.read_commands + 1
                errors_before = self._statistics.read_errors
                block = self._reread_read(member, references.get(id(member)), cancel)
                state.commands += 1
                failed = self._statistics.read_errors - errors_before
                state.read_errors += failed
                if block is not None:
                    reads[id(member)].append(block)

                if failed:
                    failed_in_a_row[id(member)] += 1
                    state.unreadable = failed_in_a_row[id(member)] >= UNREADABLE_READS
                elif block is not None:
                    failed_in_a_row[id(member)] = 0

                if member is current:
                    self._report_progress(
                        source,
                        state.commands,
                        int(state.open_frames.sum()),
                        RecoveryPhase.REREADING,
                    )

        return reads

    def _reread_read(
        self,
        member: _SweptBlock,
        reference: _Reference | None,
        cancel: CancellationToken,
    ) -> ReadBlock | None:
        first = SectorAddress(member.start - member.lead)
        total = SectorCount(member.count + member.lead)
        if reference is None:
            return self._acquire(first, total, cancel)
        return self._acquire_aligned(first, total, reference, cancel)

    def _round_references(
        self, members: list[_SweptBlock], current: _SweptBlock
    ) -> dict[int, _Reference]:
        """Give each member of a round the audio its rereads are aligned by.

        That is the end of the audio known before it: what was delivered, or
        what a block ahead holds so far. Where that shows no position, it is
        the position the block took during the sweep. A member without either
        is reread as the drive addresses it.
        """
        references: dict[int, _Reference] = {}
        if not self._align_rereads:
            return references

        known = self._position_tail
        for block in (current, *self._swept):
            if any(block is member for member in members):
                size = block.lead * SECTOR_BYTES
                tail = known[len(known) - size :]
                if size and len(tail) == size and holds_position(tail):
                    references[id(block)] = _Reference(
                        sector=SectorAddress(block.start - block.lead),
                        pcm=tail,
                        dependable=False,
                    )
                elif block.position is not None:
                    references[id(block)] = replace(block.position, dependable=False)

            body = _body(block)
            if body is None:
                known = b""
            else:
                known = (known + body)[-OVERLAP_SECTORS * SECTOR_BYTES :]

        return references

    def _vote_round(
        self,
        members: list[_SweptBlock],
        reads: dict[int, list[ReadBlock]],
        current: _SweptBlock,
        lead: SectorCount,
        expected: NDArray[np.uint32],
    ) -> None:
        """Vote on each member's round and measure its displaced reads."""
        # Audio at known positions that ends where the next block begins.
        known = self._recent

        for member in (current, *self._swept):
            state = member.reread
            if id(member) not in reads:
                known = _extended(known, _body(member))
                continue
            assert state is not None

            # The current block may compare fewer repeated sectors than its
            # command read; the blocks ahead are voted on as they were read.
            repeated = lead if member is current else member.lead
            dropped = member.lead - repeated
            chosen = state.chosen[dropped * FRAMES_PER_SECTOR :]
            open_frames = state.open_frames[dropped * FRAMES_PER_SECTOR :]
            blocks = [_trimmed(block, dropped) for block in reads[id(member)]]
            state.rounds += 1

            if blocks:
                selected = select_audio(
                    [block.pcm for block in blocks],
                    [block.c2_masks for block in blocks],
                )
                values = np.frombuffer(selected.pcm, dtype="<u4")
                chosen[open_frames] = values[open_frames]

                # A vote that does not continue the preceding audio settles
                # nothing. For a block ahead that is checked on delivery.
                lead_frames = len(expected) if member is current else 0
                state.out_of_step = member is current and not np.array_equal(
                    chosen[:lead_frames], expected
                )
                if not state.out_of_step:
                    unconfirmed = np.frombuffer(selected.suspicious, dtype=np.uint8)
                    open_frames &= unconfirmed != 0
                    open_frames[:lead_frames] = False

                state.displacements += self._displacements(
                    [block.pcm for block in blocks],
                    chosen.tobytes(),
                    known,
                    repeated,
                    in_step=not state.out_of_step,
                )

            known = _extended(known, _body(member))

    def _displacements(
        self,
        reads: list[bytes],
        chosen: bytes,
        known: bytes,
        lead: int,
        *,
        in_step: bool,
    ) -> list[int]:
        """Measure the reads of a round that hold audio from another position.

        `known` is audio at established positions that ends where the block
        begins; the command starts `lead` sectors before that.
        """
        address = len(known) - lead * SECTOR_BYTES
        if address < 0:
            return []
        if in_step:
            # The vote's audio follows on, so later positions are known too.
            known = known[:address] + chosen

        measured: dict[bytes, int | None] = {}
        for read in reads:
            if read not in measured:
                measured[read] = displacement_frames(read, known, address)

        return [frames for read in reads if (frames := measured[read]) is not None]

    def _record_reread(
        self,
        first: SectorAddress,
        lead_frames: int,
        source: SampleRange,
        open_frames: NDArray[np.bool_],
        out_of_step: bool,
    ) -> None:
        self._statistics.reread.append(source)

        suspicious = open_frames.copy()
        if out_of_step:
            # The two blocks do not fit together, and nothing shows which one
            # the drive read from the wrong position.
            if self._tail_source is not None:
                self._statistics.suspicious.append(self._tail_source)
                self._statistics.out_of_step.append(self._tail_source)
            self._statistics.out_of_step.append(source)
        else:
            # The repeated sectors were delivered with the preceding block.
            suspicious[:lead_frames] = False

        self._statistics.suspicious.extend(
            _marked_ranges(suspicious, sector_position(first))
        )

    def _acquire(
        self, first: SectorAddress, total: SectorCount, cancel: CancellationToken
    ) -> ReadBlock | None:
        """Issue one command; a failed or cached response is not a read."""
        cancel.check()
        self._statistics.read_commands += 1

        try:
            block = self._session.read(
                first,
                total,
                cancel,
                bypass_cache=self._bypass_cache,
                c2=self._settings.use_c2,
            )
            validate_read(block, first, total, self._layout.media_id)
        except (DeviceError, ShortReadError) as error:
            if not retryable_read_failure(error):
                raise
            self._statistics.read_errors += 1
            if isinstance(error, CachePreparationError):
                self._statistics.clearing_failures += 1
            return None

        if not block.fresh:
            self._statistics.nonfresh_reads += 1
            return None

        if block.c2_masks is not None:
            self._statistics.c2_marked_frames += sum(map(bool, block.c2_masks))
        return block

    def _report_progress(
        self,
        source: SampleRange,
        rereads: int,
        open_frames: int,
        phase: RecoveryPhase,
    ) -> None:
        if self._progress is not None:
            self._progress(
                RecoveryProgress(
                    source=source,
                    attempt=rereads,
                    limit=self._settings.quality.rounds * RECOVERY_ROUND,
                    open_frames=open_frames,
                    phase=phase,
                )
            )

    def _report_observation(
        self,
        source: SampleRange,
        *,
        first_command: int,
        attempt: int,
        rounds: int,
        read_errors: int,
        open_frames: int,
        settled: bool,
        limit: int | None = None,
        sweep: bool = False,
    ) -> None:
        """Report reads from the `first_command`-th command on.

        Commands are counted from one. The drive's speed may change before
        the next command.
        """
        if self._observe is None:
            return

        observation = ReadObservation(
            source=source,
            attempt=attempt,
            limit=self._attempt_limit if limit is None else limit,
            rounds=rounds,
            read_errors=read_errors,
            open_frames=open_frames,
            settled=settled,
            at_current_speed=first_command > self._speed_changed_at,
            sweep=sweep,
        )
        if self._observe(observation):
            self._speed_changed_at = self._statistics.read_commands


def _failed_outright(block: _SweptBlock) -> bool:
    """Tell whether the drive failed every ordinary command of a splittable block.

    A read that failed because the cache could not be cleared says nothing
    about the block's own command.
    """
    return block.count > 1 and 0 < len(block.reads) == block.failed_commands


def _body(block: _SweptBlock) -> bytes | None:
    """Return a block's own audio as far as it is known, or None."""
    if block.reread is not None:
        return block.reread.chosen[block.lead * FRAMES_PER_SECTOR :].tobytes()

    read = next((read for read in block.reads if read is not None), None)
    if read is None:
        return None
    return read.pcm[block.lead * SECTOR_BYTES :]


def _extended(known: bytes, body: bytes | None) -> bytes:
    """Append a block's audio to the audio known before it.

    Only as much is kept as a displaced read is looked for in. Audio that is
    not known breaks the chain of positions.
    """
    if body is None:
        return b""
    return (known + body)[-RECENT_SECTORS * SECTOR_BYTES :]


def _without_lead(read: ReadBlock | None, sectors: int) -> ReadBlock | None:
    """Drop the sectors a command repeated from the block before it."""
    if read is None:
        return None
    return _trimmed(read, sectors)


def _trimmed(read: ReadBlock, sectors: int) -> ReadBlock:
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


def _marked_ranges(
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


def _merged(ranges: list[SampleRange]) -> tuple[SampleRange, ...]:
    merged: list[SampleRange] = []

    for item in sorted(ranges, key=lambda value: (value.start, value.end)):
        if merged and item.start <= merged[-1].end:
            end = max(merged[-1].end, item.end)
            merged[-1] = SampleRange(merged[-1].start, SampleFramePosition(end))
        else:
            merged.append(item)

    return tuple(merged)
