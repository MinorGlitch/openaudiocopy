"""Reread a damaged block in rounds of sixteen commands and vote on each round.

Each round also rereads the damaged blocks that follow in the sweep. Reading
them in turn puts other audio between two reads of the same block, so the
drive's cache needs clearing once per pass, not once per block. A round
votes on the frames that are still open; when the rounds are spent, the open
frames keep the last vote's values and are reported as suspicious.
"""

from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, replace

import numpy as np
from numpy.typing import NDArray

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import ReadBlock
from openaudiocopy.core.models.recovery import (
    RECOVERY_ROUND,
    DisplacedReads,
    RecoveryPhase,
    SecureSettings,
)
from openaudiocopy.core.models.units import (
    FRAMES_PER_SECTOR,
    SECTOR_BYTES,
    SampleRange,
    SectorAddress,
    SectorCount,
    sector_position,
)

from .alignment import AlignmentCounts, KnownAudio, holds_position, read_aligned
from .blocks import (
    OVERLAP_SECTORS,
    UNREADABLE_READS,
    Findings,
    SweptBlock,
    agreed,
    body,
    extended,
    marked_ranges,
    trimmed,
)
from .commands import Commands, Tally
from .displacement import displacement_frames
from .reporting import Reporter
from .vote import select_audio


@dataclass(frozen=True, slots=True)
class Surroundings:
    """What lies around a block that is reread."""

    # The blocks read after it and not yet delivered. Damaged ones join its
    # rounds.
    ahead: deque[SweptBlock]
    # Delivered audio that ends where the block begins, kept while it lies
    # where it was addressed. Displaced reads are looked for in it.
    recent: bytes
    # The audio delivered last, whatever its state. Rereads are aligned to it.
    position_tail: bytes
    # The block delivered last.
    tail_source: SampleRange | None


@dataclass(frozen=True, slots=True)
class RereadAudio:
    pcm: bytes
    # The audio continues what was delivered before it.
    in_step: bool
    # Its last sectors are confirmed, so the next block can be compared with them.
    confirmed_tail: bool


class Rereads:
    def __init__(
        self,
        commands: Commands,
        reporter: Reporter,
        settings: SecureSettings,
        findings: Findings,
        available: SampleRange,
        alignment: AlignmentCounts,
        *,
        align: bool,
        splits_at_once: Callable[[SweptBlock], bool],
    ) -> None:
        """`splits_at_once` tells whether a damaged block is read by sector
        without being reread, so that it stays out of the rounds."""
        self._commands = commands
        self._reporter = reporter
        self._settings = settings
        self._findings = findings
        self._available = available
        self._alignment = alignment
        self._align = align
        self._splits_at_once = splits_at_once

    def reread(
        self,
        swept: SweptBlock,
        lead: SectorCount,
        source: SampleRange,
        preceding: bytes,
        around: Surroundings,
        cancel: CancellationToken,
        tally: Tally | None = None,
    ) -> RereadAudio:
        """Reread a block in rounds and return the audio of the whole command.

        `lead` is how many repeated sectors are compared with `preceding`, the
        audio delivered before the block. `tally` counts the round's commands
        for the caller as well, the blocks ahead's included.
        """
        state = swept.reread_state()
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
                members = [swept, *self._damaged_ahead(around.ahead, rounds)]
                reads = self._round(members, swept, source, around, cancel, tally)
                self._vote(members, reads, swept, lead, expected, around)
                self._report_rounds(source, swept, open_frames, lead_frames)
        finally:
            # An interrupted block is recorded as far as it got.
            self._record(
                first,
                lead_frames,
                source,
                open_frames,
                state.out_of_step,
                around.tail_source,
            )
            if state.displacements:
                self._findings.displaced.append(
                    DisplacedReads(source, tuple(state.displacements))
                )

        suspicious = bool(open_frames[lead_frames:].any())
        self._reporter.progress(
            source,
            state.commands,
            int(open_frames[lead_frames:].sum()),
            RecoveryPhase.SUSPICIOUS if suspicious else RecoveryPhase.RECOVERED,
        )

        tail_open = open_frames[-OVERLAP_SECTORS * FRAMES_PER_SECTOR :].any()
        return RereadAudio(
            pcm=chosen.tobytes(),
            in_step=not state.out_of_step,
            confirmed_tail=not tail_open,
        )

    def _report_rounds(
        self,
        source: SampleRange,
        swept: SweptBlock,
        open_frames: NDArray[np.bool_],
        lead_frames: int,
    ) -> None:
        """Report a block's state after the latest of its rounds."""
        state = swept.reread
        assert state is not None
        finished = (
            not open_frames.any() or state.rounds == self._settings.quality.rounds
        )
        self._reporter.observation(
            source,
            first_command=state.round_first_command,
            attempt=self._settings.clean_reads + state.commands,
            rounds=state.rounds,
            read_errors=swept.read_errors + state.read_errors,
            open_frames=int(open_frames[lead_frames:].sum()),
            settled=finished,
        )

    def _damaged_ahead(self, ahead: deque[SweptBlock], rounds: int) -> list[SweptBlock]:
        """Pick the blocks ahead that need this round of rereads too."""
        damaged = []
        for block in ahead:
            if block.reread is None:
                # Audio that fails its ordinary reads whatever precedes it.
                # A block that no command read at all is read by sector when
                # its turn comes, not reread.
                if agreed(block.reads, b"", use_c2=self._settings.use_c2) is not None:
                    continue
                if self._splits_at_once(block):
                    continue
                block.reread_state()
            state = block.reread
            assert state is not None
            if state.open_frames.any() and state.rounds < rounds:
                damaged.append(block)
        return damaged

    def _round(
        self,
        members: list[SweptBlock],
        current: SweptBlock,
        source: SampleRange,
        around: Surroundings,
        cancel: CancellationToken,
        tally: Tally | None,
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

        references = self._references(members, current, around)

        for _ in range(RECOVERY_ROUND):
            for member in members:
                if failed_in_a_row[id(member)] >= UNREADABLE_READS:
                    continue

                state = member.reread
                assert state is not None
                issued = Tally()
                block = self._read(member, references.get(id(member)), issued, cancel)
                if tally is not None:
                    tally.add(issued)
                if not state.round_first_command:
                    state.round_first_command = issued.first_command
                state.commands += 1
                state.read_errors += issued.errors
                if block is not None:
                    reads[id(member)].append(block)

                if issued.errors:
                    failed_in_a_row[id(member)] += 1
                    state.unreadable = failed_in_a_row[id(member)] >= UNREADABLE_READS
                elif block is not None:
                    failed_in_a_row[id(member)] = 0

                if member is current:
                    self._reporter.progress(
                        source,
                        state.commands,
                        int(state.open_frames.sum()),
                        RecoveryPhase.REREADING,
                    )

        return reads

    def _read(
        self,
        member: SweptBlock,
        reference: KnownAudio | None,
        tally: Tally,
        cancel: CancellationToken,
    ) -> ReadBlock | None:
        first, total = member.command_start, member.command_sectors
        if reference is None:
            return self._commands.issue(first, total, cancel, tally)

        aligned = read_aligned(
            lambda start, count: self._commands.issue(start, count, cancel, tally),
            self._available,
            first,
            total,
            reference,
            self._alignment,
        )
        return aligned.read

    def _references(
        self, members: list[SweptBlock], current: SweptBlock, around: Surroundings
    ) -> dict[int, KnownAudio]:
        """Give each member of a round the audio its rereads are aligned by.

        That is the end of the audio known before it: what was delivered, or
        what a block ahead holds so far. Where that shows no position, it is
        the position the block took during the sweep. A member without either
        is reread as the drive addresses it.
        """
        references: dict[int, KnownAudio] = {}
        if not self._align:
            return references

        known = around.position_tail
        for block in (current, *around.ahead):
            if any(block is member for member in members):
                size = block.lead * SECTOR_BYTES
                tail = known[len(known) - size :]
                if size and len(tail) == size and holds_position(tail):
                    references[id(block)] = KnownAudio(
                        sector=block.command_start, pcm=tail, dependable=False
                    )
                elif block.position is not None:
                    references[id(block)] = replace(block.position, dependable=False)

            audio = body(block)
            if audio is None:
                known = b""
            else:
                known = (known + audio)[-OVERLAP_SECTORS * SECTOR_BYTES :]

        return references

    def _vote(
        self,
        members: list[SweptBlock],
        reads: dict[int, list[ReadBlock]],
        current: SweptBlock,
        lead: SectorCount,
        expected: NDArray[np.uint32],
        around: Surroundings,
    ) -> None:
        """Vote on each member's round and measure its displaced reads."""
        # Audio at known positions that ends where the next block begins.
        known = around.recent

        for member in (current, *around.ahead):
            state = member.reread
            if id(member) not in reads:
                known = extended(known, body(member))
                continue
            assert state is not None

            # The current block may compare fewer repeated sectors than its
            # command read; the blocks ahead are voted on as they were read.
            repeated = lead if member is current else member.lead
            dropped = member.lead - repeated
            chosen = state.chosen[dropped * FRAMES_PER_SECTOR :]
            open_frames = state.open_frames[dropped * FRAMES_PER_SECTOR :]
            blocks = [trimmed(block, dropped) for block in reads[id(member)]]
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

                state.displacements += _displacements(
                    [block.pcm for block in blocks],
                    chosen.tobytes(),
                    known,
                    repeated,
                    in_step=not state.out_of_step,
                )

            known = extended(known, body(member))

    def _record(
        self,
        first: SectorAddress,
        lead_frames: int,
        source: SampleRange,
        open_frames: NDArray[np.bool_],
        out_of_step: bool,
        tail_source: SampleRange | None,
    ) -> None:
        findings = self._findings
        findings.reread.append(source)

        suspicious = open_frames.copy()
        if out_of_step:
            # The two blocks do not fit together, and nothing shows which one
            # the drive read from the wrong position.
            if tail_source is not None:
                findings.suspicious.append(tail_source)
                findings.out_of_step.append(tail_source)
            findings.out_of_step.append(source)
        else:
            # The repeated sectors were delivered with the preceding block.
            suspicious[:lead_frames] = False

        findings.suspicious.extend(marked_ranges(suspicious, sector_position(first)))


def _displacements(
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
