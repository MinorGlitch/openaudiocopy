"""Read audio so that every delivered frame was seen more than once.

A block is delivered after one C2-clean read, or two identical reads, that
continue the audio delivered before it. Any other outcome starts rereading in
rounds of sixteen commands (see `rereads`). When the rounds are spent, the
open frames keep the last vote's values and are reported as suspicious. The
reader never withholds audio.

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

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import (
    DeviceError,
    DeviceErrorCode,
    ReadBlock,
    ReadSession,
)
from openaudiocopy.core.models.disc import DiscLayout, DriveInfo
from openaudiocopy.core.models.measurements import ReadEffort
from openaudiocopy.core.models.recovery import (
    PositionSource,
    ReadAlignment,
    ReadObservation,
    RecoveryProgress,
    RecoveryReport,
    RecoveryStatus,
    SecureSettings,
    StartSynchronisation,
)
from openaudiocopy.core.models.units import (
    FRAMES_PER_SECTOR,
    SECTOR_BYTES,
    SampleRange,
    SectorAddress,
    SectorCount,
    merge_ranges,
    sector_position,
)

from .alignment import (
    GUARD_SECTORS,
    POSITION_GUARD_SECTORS,
    POSITION_TRIALS,
    AlignmentCounts,
    KnownAudio,
    command_window,
    holds_position,
    position_probe,
    read_aligned,
    start_position,
)
from .blocks import (
    OVERLAP_SECTORS,
    RECENT_SECTORS,
    Findings,
    SweptBlock,
    agreed,
    failed_outright,
    trimmed,
)
from .commands import Commands, Tally
from .reporting import Reporter
from .rereads import Rereads, Surroundings
from .sectors import SectorAudio, read_by_sector

# Damage is reread, and at worst reported, a whole block at a time.
BLOCK_SECTORS = 20
# After this many failed commands, a sweep's ordinary reads are reported
# before the sweep goes on, so that the drive can be slowed down for the
# rest of it. A single failure is often a stray one.
SWEEP_FAILURES = 2
# Sectors an aligned command may read beside its block and the repeated ones.
ALIGNED_GUARD_ROOM = GUARD_SECTORS + POSITION_GUARD_SECTORS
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


@dataclass(slots=True)
class _SweepFailures:
    """Commands of a sweep's ordinary reads that the drive itself failed."""

    # The first command since the sweep began or was last reported.
    first_command: int
    total: int = 0
    # Failed since then, and the blocks they belong to.
    recent: int = 0
    blocks: list[SweptBlock] = field(default_factory=list)
    reported: bool = False

    def note(self, block: SweptBlock, failed: int) -> None:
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
        _check_setup(drive, available, settings, block_sectors)

        self._layout = session.layout
        self._drive = drive
        self._available = available
        self._settings = settings
        self._effort = effort

        # The ordinary reads are aligned on a drive without accurate stream.
        self._align_sweeps = settings.align_reads
        # Exact Audio Copy aligns its rereads on every drive. Setting this
        # alone would do the same here.
        self._align_rereads = settings.align_reads
        self._guard_room = ALIGNED_GUARD_ROOM if self._align_rereads else 0

        wanted = BLOCK_SECTORS if block_sectors is None else block_sectors
        room = drive.max_read_sectors - OVERLAP_SECTORS - self._guard_room
        self._block_limit = SectorCount(max(1, min(BLOCK_SECTORS, wanted, room)))
        bypass_cache = settings.bypass_cache and drive.supports_cache_bypass

        self._sweep_sectors = SectorCount(0)
        if bypass_cache and not settings.block_by_block:
            # A sweep ends where a block ends, or its last block would not be
            # the one the caller asks for next.
            blocks = -(-drive.fresh_sweep_sectors // self._block_limit)
            self._sweep_sectors = SectorCount(blocks * self._block_limit)
        self._planned_end: SectorAddress | None = None
        if planned is not None:
            last_frame = min(planned.end, available.end)
            self._planned_end = SectorAddress(-(-last_frame // FRAMES_PER_SECTOR))
        # Blocks already read by the current sweep and not yet delivered.
        self._swept: deque[SweptBlock] = deque()

        self._commands = Commands(
            session, bypass_cache=bypass_cache, use_c2=settings.use_c2
        )
        self._findings = Findings()
        self._alignment = AlignmentCounts()
        self._reporter = Reporter(settings, self._commands, progress, observe)
        self._rereads = Rereads(
            self._commands,
            self._reporter,
            settings,
            self._findings,
            available,
            self._alignment,
            align=self._align_rereads,
            splits_at_once=self._splits_at_once,
        )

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
        counts = self._commands.counts
        findings = self._findings

        if not counts.issued:
            status = RecoveryStatus.NOT_RUN
        elif findings.suspicious:
            status = RecoveryStatus.SUSPICIOUS
        elif findings.reread:
            status = RecoveryStatus.RECOVERED
        elif self._settings.use_c2:
            status = RecoveryStatus.C2_CLEAN
        else:
            status = RecoveryStatus.CONSISTENT

        alignment = None
        if self._align_rereads:
            counted = self._alignment
            alignment = ReadAlignment(
                shifted_reads=counted.shifted_reads,
                minimum_shift_frames=counted.minimum_shift_frames,
                maximum_shift_frames=counted.maximum_shift_frames,
                unmatched_reads=counted.unmatched_reads,
                incomplete_reads=counted.incomplete_reads,
                synchronisations=tuple(findings.synchronisations),
            )

        return RecoveryReport(
            status=status,
            read_commands=counts.issued,
            read_errors=counts.errors,
            nonfresh_reads=counts.nonfresh_reads,
            c2_marked_frames=counts.c2_marked_frames,
            reread_ranges=merge_ranges(findings.reread),
            suspicious_ranges=merge_ranges(findings.suspicious),
            out_of_step_ranges=merge_ranges(findings.out_of_step),
            displaced_reads=tuple(findings.displaced),
            alignment=alignment,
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
            self._findings.synchronisations.append(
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
            dropped = swept.lead - lead
            reads = [None if read is None else trimmed(read, dropped) for read in reads]

        preceding = self._tail[len(self._tail) - lead * SECTOR_BYTES :]
        source = SampleRange(
            sector_position(start), sector_position(SectorAddress(start + count))
        )
        sectors: SectorAudio | None = None

        try:
            pcm = agreed(reads, preceding, use_c2=self._settings.use_c2)
            # A block reread ahead is not about to be reread as its ordinary
            # reads suggest. It reports what those rounds left instead.
            reread_ahead = swept.reread is not None and swept.reread.rounds > 0
            if pcm is not None or not reread_ahead:
                self._reporter.observation(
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
            if pcm is None and self._splits_at_once(swept):
                # The same command would fail again. Its sectors are read
                # one at a time straight away.
                self._findings.reread.append(source)
                sectors = self._read_by_sector(start, count, cancel)
                confirmed_tail = sectors.confirmed_tail
                pcm = preceding + sectors.pcm
            elif pcm is None:
                marked = len(self._findings.suspicious)
                reread = self._rereads.reread(
                    swept, lead, source, preceding, self._surroundings(), cancel
                )
                pcm = reread.pcm
                in_step = reread.in_step
                confirmed_tail = reread.confirmed_tail

                state = swept.reread
                unreadable = state is not None and state.unreadable and count > 1
                if unreadable and not self._align_sweeps:
                    # What the block was reported for is found out sector by
                    # sector instead.
                    del self._findings.suspicious[marked:]
                    sectors = self._read_by_sector(start, count, cancel)
                    confirmed_tail = sectors.confirmed_tail
                    pcm = pcm[: lead * SECTOR_BYTES] + sectors.pcm

            if sectors is not None:
                self._report_sector_outcome(source, swept, sectors)
        finally:
            # A cancelled block still accounts for the commands it issued.
            self._report_effort(source, swept, lead, sectors)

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

    def _surroundings(self) -> Surroundings:
        return Surroundings(
            ahead=self._swept,
            recent=self._recent,
            position_tail=self._position_tail,
            tail_source=self._tail_source,
        )

    def _read_by_sector(
        self, start: SectorAddress, count: SectorCount, cancel: CancellationToken
    ) -> SectorAudio:
        return read_by_sector(
            start,
            count,
            commands=self._commands,
            rereads=self._rereads,
            reporter=self._reporter,
            findings=self._findings,
            settings=self._settings,
            position_tail=self._position_tail,
            tail_source=self._tail_source,
            cancel=cancel,
        )

    def _report_effort(
        self,
        source: SampleRange,
        swept: SweptBlock,
        lead: SectorCount,
        sectors: SectorAudio | None,
    ) -> None:
        """Report what reading a block asked of the drive, as Track quality counts."""
        if self._effort is None:
            return

        # The ordinary reads were made during the sweep, and rereads may have
        # been made while an earlier block was reread. Taking a position only
        # sets the reading up. Like Exact Audio Copy's Track quality, the
        # measure leaves such reads out.
        commands = swept.commands - swept.position_commands
        if swept.reread is not None:
            commands += swept.reread.commands
        # Each command of a block read by sector asks for one sector.
        split_commands = 0 if sectors is None else sectors.commands
        total = self._command_sectors(swept, lead)
        self._effort(
            ReadEffort(
                source=source,
                baseline_sectors=self._settings.clean_reads * total,
                requested_sectors=commands * total + split_commands,
            )
        )

    def _command_sectors(self, block: SweptBlock, lead: SectorCount) -> SectorCount:
        """Return the sectors one command of a block asks for."""
        if not self._align_sweeps:
            return SectorCount(block.count + lead)

        _, sectors = self._window(
            block.command_start, block.command_sectors, GUARD_SECTORS
        )
        return sectors

    def _splits_at_once(self, block: SweptBlock) -> bool:
        """Tell whether a block is read by sector without being reread first.

        Aligned reading never splits a block: a sector on its own has no
        audio before it to be aligned to.
        """
        return not self._align_sweeps and failed_outright(block)

    def _report_sector_outcome(
        self, source: SampleRange, swept: SweptBlock, sectors: SectorAudio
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

        self._reporter.observation(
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
    ) -> SweptBlock:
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
    ) -> list[SweptBlock]:
        """Read the blocks ahead, once from first to last for each ordinary read."""
        end = self._sweep_end(start, call_end)
        blocks = self._sweep_blocks(start, count, end)
        source = SampleRange(
            sector_position(start), sector_position(SectorAddress(end))
        )
        planned = self._settings.clean_reads * len(blocks)
        issued = Tally()
        failures = _SweepFailures(first_command=self._commands.issued + 1)

        for _ in range(self._settings.clean_reads):
            preceding: SweptBlock | None = None
            for block in blocks:
                tally = Tally()
                read = self._ordinary_read(block, preceding, tally, cancel)
                preceding = block
                issued.add(tally)
                if not block.first_command:
                    block.first_command = tally.first_command
                block.commands += tally.commands
                block.read_errors += tally.errors
                block.failed_commands += tally.drive_failures

                if read is not None and block.reads:
                    earlier = block.reads[0]
                    if earlier is not None and earlier.pcm == read.pcm:
                        # Hold one copy of audio that both readings agree on.
                        read = replace(read, pcm=earlier.pcm)
                block.reads.append(read)

                if tally.drive_failures:
                    failures.note(block, tally.drive_failures)
                if failures.recent >= SWEEP_FAILURES and issued.commands < planned:
                    self._report_sweep(
                        source, failures, issued.commands, planned, settled=False
                    )
                    failures.restart(self._commands.issued + 1)

        if failures.reported and failures.first_command <= self._commands.issued:
            # What the reads after the last report found.
            self._report_sweep(source, failures, planned, planned, settled=True)
        return blocks

    def _sweep_blocks(
        self, start: SectorAddress, count: SectorCount, end: int
    ) -> list[SweptBlock]:
        """Divide a sweep into blocks, each command repeating the end of the one
        before."""
        blocks = []
        position = start
        size = count
        tail = self._position_tail if self._align_sweeps else self._tail
        tail_sectors = min(OVERLAP_SECTORS, len(tail) // SECTOR_BYTES)

        while position < end:
            room = self._drive.max_read_sectors - size - self._guard_room
            lead = SectorCount(max(0, min(tail_sectors, room)))
            blocks.append(SweptBlock(start=position, count=size, lead=lead))

            tail_sectors = min(OVERLAP_SECTORS, tail_sectors + size)
            position = SectorAddress(position + size)
            size = SectorCount(min(self._block_limit, end - position))
        return blocks

    def _ordinary_read(
        self,
        block: SweptBlock,
        preceding: SweptBlock | None,
        tally: Tally,
        cancel: CancellationToken,
    ) -> ReadBlock | None:
        """Make one ordinary read of a block during a sweep.

        `preceding` is the block the sweep read just before it, if any.
        """
        first, total = block.command_start, block.command_sectors
        if not self._align_sweeps or block.unplaced:
            return self._commands.issue(first, total, cancel, tally)

        # A position an earlier pass took serves every pass of the block.
        reference = block.position
        if reference is None:
            reference = self._chained_reference(block, preceding)
        if reference is None:
            first_read = self._take_position(block, tally, cancel)
            reference = block.position
            if reference is None:
                # The block needs no position, or the read failed. Either
                # way it was this pass's read of the block.
                return first_read

        aligned = read_aligned(
            lambda start, count: self._commands.issue(start, count, cancel, tally),
            self._available,
            first,
            total,
            reference,
            self._alignment,
        )
        return aligned.read

    def _chained_reference(
        self, block: SweptBlock, preceding: SweptBlock | None
    ) -> KnownAudio | None:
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
        return KnownAudio(sector=block.command_start, pcm=tail, dependable=dependable)

    def _take_position(
        self, block: SweptBlock, tally: Tally, cancel: CancellationToken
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
        first, total = block.command_start, block.command_sectors
        window_first, window_total = self._window(first, total, POSITION_GUARD_SECTORS)

        earlier = self._earlier_positions.get(window_first)
        if earlier is not None and earlier.count == window_total:
            block.position = KnownAudio(
                sector=window_first, pcm=earlier.pcm, search_from=earlier.search_from
            )
            self._findings.synchronisations.append(
                replace(earlier.synchronisation, source=PositionSource.EARLIER_POSITION)
            )
            return None

        position_tally = Tally()
        try:
            first_read = self._commands.issue(
                window_first, window_total, cancel, position_tally
            )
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
                trial = self._commands.issue(
                    window_first, window_total, cancel, position_tally
                )
                trials.append(None if trial is None else trial.pcm)
            block.position_commands += position_tally.commands
        finally:
            tally.add(position_tally)

        position = start_position(first_read.pcm, trials, probe)
        block.position = KnownAudio(
            sector=window_first,
            pcm=position.pcm[: probe.stop],
            search_from=probe.start,
        )
        synchronisation = StartSynchronisation(
            sector=window_first + probe.start // SECTOR_BYTES,
            trial_offsets=position.trial_offsets,
            offset_frames=position.offset_frames,
        )
        self._findings.synchronisations.append(synchronisation)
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
        return command_window(self._available, first, total, after)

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
        self._reporter.observation(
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


def _check_setup(
    drive: DriveInfo,
    available: SampleRange,
    settings: SecureSettings,
    block_sectors: SectorCount | None,
) -> None:
    """Refuse a drive, region or settings that secure reading cannot use."""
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
