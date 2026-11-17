"""Bounded independent rereads behind the ordinary addressed-reading interface."""

import time
from collections.abc import Callable
from dataclasses import dataclass, field, replace

from openaudiocopy.core.c2 import valid_masks
from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.devices import (
    CachePreparationError,
    DeviceError,
    DeviceErrorCode,
    GroupReadSession,
    ReadBlock,
    ReadRequest,
    ReadSession,
    validate_read_group,
)
from openaudiocopy.core.models.disc import DiscLayout, DriveInfo
from openaudiocopy.core.models.measurements import ReadEffort
from openaudiocopy.core.models.recovery import (
    RECOVERY_AGREEMENTS,
    RECOVERY_ROUND,
    ReadObservation,
    ReconstructedSpan,
    RecoveryPhase,
    RecoveryProgress,
    RecoveryReport,
    RecoveryStatus,
    SecureSettings,
)
from openaudiocopy.core.models.units import (
    FRAMES_PER_SECTOR,
    SampleFrameOffset,
    SampleFramePosition,
    SampleRange,
    SectorAddress,
    SectorCount,
    sector_position,
)

from ..conflicts import ReadConflicts
from ..samples import PcmBlock
from ..saved_audio import SavedReading, UnresolvedRead
from ..sequential import ShortReadError, retryable_read_failure, validate_read
from .agreement import ReadAgreement, assess_reads, compare_reads
from .alignment import Anchor, Candidate, align_read, displaced_overlap
from .blocks import BlockHistory, SmallerRead, subdivide
from .checks import check_recovery
from .confirmed import ConfirmedAudio, ConflictingAudio, clip_portions, clip_sources
from .groups import CollectedRead, collect
from .overlap import OverlapResult, PreviousOverlap, PreviousReadLimit
from .progress import ReadProgress
from .reconstruction import Reconstruction, unresolved_anchor
from .windows import ReadWindows
from .work import RecoveryWork

OVERLAP_FRAMES = FRAMES_PER_SECTOR
MAXIMUM_SHIFT = FRAMES_PER_SECTOR
MAX_RECORDED_SPANS = 4096
# Recovery explores three translated windows before a contextual request.
CONTEXT_READ_INTERVAL = 4


class SecureReadError(DeviceError):
    def __init__(self, report: RecoveryReport) -> None:
        super().__init__(
            DeviceErrorCode.UNRESOLVED,
            "Independent reads could not resolve all requested audio",
        )

        self.report = report


class PreviousReadError(SecureReadError):
    """Later reads withdrew acceptance of audio already delivered to the caller."""


@dataclass(slots=True)
class _ReadStatistics:
    # Resume may finish a clean saved acquisition without issuing a new command.
    checked_clean: bool = False
    attempts: int = 0
    independent_reads: int = 0
    nonfresh_reads: int = 0
    read_errors: int = 0
    cache_read_errors: int = 0
    c2_marked_frames: int = 0
    shifted_reads: int = 0
    alignment_rejections: int = 0
    partial_overlap_reads: int = 0
    recovered: list[SampleRange] = field(default_factory=list)
    boundary_limited: list[SampleRange] = field(default_factory=list)
    reconstructed: list[ReconstructedSpan] = field(default_factory=list)
    reconstructed_frames: int = 0
    omitted_source_spans: int = 0
    unresolved: tuple[SampleRange, ...] = ()
    pending: tuple[SampleRange, ...] = ()
    baseline_sectors: int = 0
    requested_sectors: int = 0
    reused_frames: int = 0
    conflicting_reads: ReadConflicts = field(default_factory=ReadConflicts)
    conflicting_order: ReadConflicts = field(default_factory=ReadConflicts)
    # Unfinished ranges and the preceding tail still checked by overlap reads.
    # Detailed source records may reach their cap before these frames settle.
    pending_reconstructed: list[SampleRange] = field(default_factory=list)
    retained_tail: SampleRange | None = None

    def conflicting_block(
        self,
        source: SampleRange,
        conflicts: tuple[SampleRange, ...],
        *,
        ordering: bool = False,
    ) -> None:
        if not conflicts:
            return
        incoming = tuple(
            SampleRange(
                SampleFramePosition(source.start + conflict.start),
                SampleFramePosition(source.start + conflict.end),
            )
            for conflict in conflicts
        )
        history = self.conflicting_order if ordering else self.conflicting_reads
        history.include(incoming)

    def recovered_block(self, span: SampleRange) -> None:
        self._append_range(self.recovered, span)

    def limited_block(self, span: SampleRange) -> None:
        self._append_range(self.boundary_limited, span)

    def reconstructed_block(self, spans: tuple[ReconstructedSpan, ...]) -> None:
        self.reconstructed_frames += sum(span.source.frames for span in spans)
        ranges = sorted(
            (*self.pending_reconstructed, *(span.source for span in spans)),
            key=lambda source: source.start,
        )
        self.pending_reconstructed = []
        for source in ranges:
            if (
                self.pending_reconstructed
                and source.start <= self.pending_reconstructed[-1].end
            ):
                previous = self.pending_reconstructed.pop()
                source = SampleRange(previous.start, max(previous.end, source.end))
            self.pending_reconstructed.append(source)
        remaining = MAX_RECORDED_SPANS - len(self.reconstructed)
        self.reconstructed.extend(spans[:remaining])
        self.omitted_source_spans += max(0, len(spans) - remaining)

    def discard_source(self, source: SampleRange) -> None:
        self.reconstructed_frames -= self.release_source(source)
        previous_sources = self.reconstructed
        if not previous_sources:
            return
        outside = (
            SampleRange(
                min(source.start, *(span.source.start for span in previous_sources)),
                source.start,
            ),
            SampleRange(
                source.end,
                max(source.end, *(span.source.end for span in previous_sources)),
            ),
        )
        retained_sources = []
        for span in previous_sources:
            for extent in outside:
                first = max(extent.start, span.source.start)
                last = min(extent.end, span.source.end)
                if first < last:
                    retained_sources.append(
                        replace(
                            span,
                            source=SampleRange(first, last),
                            observations=tuple(
                                replace(
                                    item,
                                    word_offset=item.word_offset
                                    + (first - span.source.start) * 2,
                                )
                                for item in span.observations
                            ),
                        )
                    )
        self.reconstructed = retained_sources

    def delivered_block(
        self, source: SampleRange, retained_tail: SampleRange | None
    ) -> None:
        """Keep accounting for the one tail that later reads can invalidate."""
        if self.retained_tail is not None and self.retained_tail != retained_tail:
            self.release_source(self.retained_tail)
        self.retained_tail = retained_tail
        if retained_tail is None or (
            source.end <= retained_tail.start or source.start >= retained_tail.end
        ):
            self.release_source(source)
            return
        if source.start < retained_tail.start:
            self.release_source(SampleRange(source.start, retained_tail.start))
        if retained_tail.end < source.end:
            self.release_source(SampleRange(retained_tail.end, source.end))

    def release_source(self, source: SampleRange) -> int:
        retained = []
        removed = 0
        for pending in self.pending_reconstructed:
            first = max(pending.start, source.start)
            last = min(pending.end, source.end)
            if first >= last:
                retained.append(pending)
                continue
            removed += last - first
            if pending.start < first:
                retained.append(SampleRange(pending.start, first))
            if last < pending.end:
                retained.append(SampleRange(last, pending.end))
        self.pending_reconstructed = retained
        return removed

    @staticmethod
    def _append_range(ranges: list[SampleRange], span: SampleRange) -> None:
        if ranges and ranges[-1].end == span.start:
            ranges[-1] = SampleRange(ranges[-1].start, span.end)
        else:
            ranges.append(span)

    def report(self) -> RecoveryReport:
        if self.unresolved:
            status = RecoveryStatus.UNRESOLVED
        elif self.pending:
            status = RecoveryStatus.INCOMPLETE
        elif self.recovered:
            status = RecoveryStatus.RECOVERED
        elif self.attempts or self.checked_clean:
            status = RecoveryStatus.CONSISTENT
        else:
            status = RecoveryStatus.NOT_RUN

        return RecoveryReport(
            status=status,
            attempts=self.attempts,
            independent_reads=self.independent_reads,
            nonfresh_reads=self.nonfresh_reads,
            read_errors=self.read_errors,
            cache_read_errors=self.cache_read_errors,
            c2_marked_frames=self.c2_marked_frames,
            shifted_reads=self.shifted_reads,
            alignment_rejections=self.alignment_rejections,
            recovered_ranges=tuple(self.recovered),
            unresolved_ranges=self.unresolved or self.pending,
            partial_overlap_reads=self.partial_overlap_reads,
            boundary_limited_ranges=tuple(self.boundary_limited),
            reconstructed_spans=tuple(self.reconstructed),
            reconstructed_frames=self.reconstructed_frames,
            omitted_source_spans=self.omitted_source_spans,
            baseline_sectors=self.baseline_sectors,
            requested_sectors=self.requested_sectors,
            reused_frames=self.reused_frames,
            conflicting_read_ranges=tuple(self.conflicting_reads.ranges),
            conflicting_ranges_compacted=self.conflicting_reads.compacted,
            conflicting_order_ranges=tuple(self.conflicting_order.ranges),
            conflicting_order_ranges_compacted=self.conflicting_order.compacted,
        )


class SecureReader:
    """Per-track reader. The device must report freshness, never just success.

    One C2-clean acquisition or two matching PCM acquisitions suffice. Problems
    trigger complete recovery rounds, with local confidence for uncontested positions
    and stricter support for competing values or ordering uncertainty. Quality
    selects the finite total attempt budget across collection and revisits.
    """

    def __init__(
        self,
        session: ReadSession,
        drive: DriveInfo,
        available: SampleRange,
        settings: SecureSettings,
        progress: Callable[[RecoveryProgress], None] | None = None,
        *,
        effort: Callable[[ReadEffort], None] | None = None,
        observe: Callable[[ReadObservation], None] | None = None,
        clock: Callable[[], float] = time.monotonic,
        saved: SavedReading | None = None,
        checkpoint: Callable[[RecoveryReport, ReadEffort, float], None] | None = None,
        block_sectors: SectorCount | None = None,
    ) -> None:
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

        self._session, self._drive = session, drive
        self._layout = session.layout
        self._available, self._settings, self._progress = available, settings, progress
        self._effort = effort
        self._observe, self._clock = observe, clock
        self._statistics = _ReadStatistics()
        self._saved = saved
        self._work = RecoveryWork(
            saved.read_work() if saved is not None else (),
            saved.save_work if saved is not None else None,
        )
        self._checkpoint = checkpoint
        self._pending_read: UnresolvedRead | None = None
        self._completed_read: UnresolvedRead | None = None
        self._previous_overlap: PreviousOverlap | None = None
        self._overlap_loaded = False
        self._collected: dict[int, CollectedRead] = {}
        self._subdivided: dict[int, BlockHistory] = {}
        self._live_read_ids: dict[SampleRange, set[int]] = {}
        self._replaying = False
        self._group_control_reported = False
        self._clean_group_observation: ReadObservation | None = None
        self._anchor: Anchor | None = None
        self._position_disputed = False
        self._end: SampleFramePosition | None = None
        self._attempt_limit = settings.quality.attempts
        self._prepared_source: SampleRange | None = None
        self._count_reuse = True
        self._windows = ReadWindows(
            SectorAddress(available.start // FRAMES_PER_SECTOR),
            SectorAddress(available.end // FRAMES_PER_SECTOR),
            SectorCount(min(drive.max_read_sectors, 64)),
            settings.align_reads,
        )
        if self._windows.payload_limit < 1:
            raise DeviceError(
                DeviceErrorCode.UNSUPPORTED,
                "Read limit is too small for overlap alignment",
            )
        self._block_limit = self._windows.payload_limit
        if block_sectors is not None:
            if block_sectors < 1:
                raise ValueError("Secure block size must be positive")
            self._block_limit = min(self._block_limit, block_sectors)

    @property
    def layout(self) -> DiscLayout:
        return self._layout

    @property
    def _align_reads(self) -> bool:
        return self._settings.align_reads or self._position_disputed

    def _check_recovery(
        self,
        observations: list[ReadBlock],
        candidates: list[Candidate],
        wanted: SampleRange,
        anchor: Anchor | None,
        cancel: CancellationToken,
        *,
        inherited_reads: int,
    ) -> Reconstruction:
        if self._position_disputed:
            anchor = anchor or self._anchor
            if anchor is None:
                return unresolved_anchor(wanted)
            inherited_reads = len(observations)
        result = check_recovery(
            observations,
            candidates,
            wanted,
            anchor,
            cancel,
            align_reads=self._align_reads,
            inherited_reads=inherited_reads,
        )
        if result.anchor_conflict:
            self._position_disputed = True
            self._anchor = anchor
        return result

    def _restore_candidates(
        self,
        reading: UnresolvedRead,
        anchor: Anchor | None,
        cancel: CancellationToken,
    ) -> list[Candidate]:
        self._position_disputed |= reading.position_disputed
        if anchor is not None and any(
            displaced_overlap(block, anchor, cancel) for block in reading.observations
        ):
            self._position_disputed = True
            self._anchor = anchor

        candidates = []
        for block in reading.observations:
            candidate = align_read(
                block,
                reading.source,
                anchor if self._align_reads else None,
                MAXIMUM_SHIFT,
                cancel,
            )
            if candidate is not None:
                candidates.append(candidate)
        return candidates

    def _check_clean(
        self, candidates: list[Candidate], cancel: CancellationToken
    ) -> ReadAgreement | None:
        """Apply the same initial-read policy to live and retained acquisitions."""
        pending = self._pending_read
        assert pending is not None
        if pending.recovering:
            return None

        problem = (
            self._position_disputed
            or pending.position_disputed
            or pending.inherited_reads > 0
            or pending.rejected_rounds > 0
            or pending.assessed
            or pending.needs_following_context
            or pending.attempts - pending.cache_read_errors != len(pending.observations)
            or len(candidates) != len(pending.observations)
            or any(
                candidate.shift != 0
                or candidate.partial_overlap
                or candidate.has_c2
                or candidate.pcm != candidates[0].pcm
                for candidate in candidates
            )
            or (
                self._settings.use_c2
                and any(block.c2_masks is None for block in pending.observations)
            )
        )
        if problem:
            self._pending_read = replace(pending, recovering=True)
            return None
        if len(candidates) < self._settings.clean_reads:
            return None

        return compare_reads(
            candidates, pending.source.frames, self._settings.clean_reads, cancel
        )

    def _assess_block(
        self,
        confirmed: ConfirmedAudio,
        observations: list[ReadBlock],
        candidates: list[Candidate],
        anchor: Anchor | None,
        cancel: CancellationToken,
    ) -> tuple[Reconstruction, ReadAgreement]:
        """Apply one completed comparison to either live or restored originals."""
        assert self._pending_read is not None
        clean = self._check_clean(candidates, cancel)
        if clean is not None and clean.pcm is not None:
            return Reconstruction(ordering_required=False, agreement=clean), clean

        if not self._pending_read.recovering:
            # Cache-only failures can exhaust a round without yielding enough
            # audio. They do not establish a PCM or positioning problem.
            self._pending_read = replace(self._pending_read, check_after_reads=None)
            outcome = ReadAgreement(
                None,
                (
                    SampleRange(
                        SampleFramePosition(0),
                        SampleFramePosition(confirmed.source.frames),
                    ),
                ),
            )
            return Reconstruction(ordering_required=False, agreement=outcome), outcome

        self._pending_read = replace(self._pending_read, recovering=True)
        result = self._check_recovery(
            observations,
            candidates,
            confirmed.source,
            anchor,
            cancel,
            inherited_reads=self._pending_read.inherited_reads,
        )
        round_complete = (
            self._pending_read.attempts % RECOVERY_ROUND == 0
            or not self._work.remaining(
                confirmed.source, self._settings.quality.attempts
            )
        )
        if not round_complete and (
            result.agreement.conflicting_ranges or result.agreement.ordering_conflicts
        ):
            # Fragment placement can expose a dispute absent from the positional
            # vote. Do not publish a transient majority before its round finishes.
            result = replace(
                result,
                agreement=replace(
                    result.agreement,
                    pcm=None,
                    portions=(),
                    unresolved=(
                        SampleRange(
                            SampleFramePosition(0),
                            SampleFramePosition(confirmed.source.frames),
                        ),
                    ),
                ),
            )
        outcome = self._keep_confirmed(confirmed, result)

        # _keep_confirmed may replace or withdraw earlier coverage. Only after
        # that publication succeeds can this comparison's due marker be cleared.
        assert self._pending_read is not None
        self._pending_read = replace(
            self._pending_read,
            recovering=True,
            unresolved=tuple(
                span.shifted(SampleFrameOffset(confirmed.source.start))
                for span in outcome.unresolved
            ),
            check_after_reads=None,
            rejected_rounds=self._pending_read.rejected_rounds
            + int(outcome.pcm is None),
            needs_following_context=result.needs_following_context,
        )
        return result, outcome

    @property
    def report(self) -> RecoveryReport:
        report = self._statistics.report()
        if self._settings.use_c2 and report.status == RecoveryStatus.CONSISTENT:
            report = replace(report, status=RecoveryStatus.C2_CLEAN)
        remaining = tuple(
            read.source for read in self._collected.values() if read.packets
        ) + tuple(
            item.reading.source
            for item in self._subdivided.values()
            if item.accepted_pcm is None
        )
        if remaining:
            report = replace(
                report,
                status=(
                    RecoveryStatus.UNRESOLVED
                    if self._statistics.unresolved
                    else RecoveryStatus.INCOMPLETE
                ),
                unresolved_ranges=tuple(
                    dict.fromkeys((*report.unresolved_ranges, *remaining))
                ),
            )
        return report

    @property
    def payload_limit(self) -> SectorCount:
        """Audio per recovery block after reserving command variation and overlap."""
        return SectorCount(self._block_limit)

    @property
    def delivery_limit(self) -> SectorCount:
        groups = 1
        if isinstance(self._session, GroupReadSession):
            groups = min(8, max(1, self._session.group_read_limit))
        return SectorCount(self._block_limit * groups)

    def prepare(
        self,
        source: SampleRange,
        cancel: CancellationToken,
        progress: Callable[[int], None],
        timing: Callable[[SampleRange, float], None] | None = None,
    ) -> None:
        """Collect the track before delivering PCM, revisiting deferred regions.

        The first traversal spends at most one recovery round per region. Later
        audio can still be captured when a region fails; a second traversal uses
        each region's remaining quota. Both use ordinary addressed recovery and
        its saved originals. Candidates never become output or overlap anchors.
        """
        if self._saved is None:
            raise ValueError("Track preparation requires saved reading storage")
        if (
            source.start % FRAMES_PER_SECTOR
            or source.end % FRAMES_PER_SECTOR
            or source.start < self._available.start
            or source.end > self._available.end
        ):
            raise ValueError("Preparation requires an available sector range")

        self._prepared_source = None
        limit = self._settings.quality.attempts
        try:
            for attempt_limit in dict.fromkeys((min(RECOVERY_ROUND, limit), limit)):
                self._attempt_limit = attempt_limit
                while True:
                    spent = self._work.spent
                    unresolved = self._unresolved_saved(source, cancel)
                    self._collect_track(source, cancel, progress, timing)
                    self._count_reuse = False
                    remaining = self._unresolved_saved(source, cancel)
                    if not remaining:
                        break
                    if self._work.spent == spent and remaining == unresolved:
                        # No new acquisition or coverage change: every region has
                        # had a turn, including saved checks at exhausted owners.
                        break
                    if attempt_limit < limit:
                        # Capture the whole track before spending later rounds.
                        break
                if not remaining:
                    break
        finally:
            self._attempt_limit = limit
            self._count_reuse = True

        self._statistics.unresolved = self._unresolved_saved(source, cancel)
        self._statistics.pending = ()
        if self._statistics.unresolved:
            raise SecureReadError(self.report)
        self._prepared_source = source

    def _collect_track(
        self,
        source: SampleRange,
        cancel: CancellationToken,
        progress: Callable[[int], None],
        timing: Callable[[SampleRange, float], None] | None,
    ) -> None:
        start = source.start // FRAMES_PER_SECTOR
        end = source.end // FRAMES_PER_SECTOR
        position = start
        while position < end:
            cancel.check()
            count = SectorCount(min(self.delivery_limit, end - position))
            requested = SampleRange(
                sector_position(SectorAddress(position)),
                sector_position(SectorAddress(position + count)),
            )
            advance = position + count
            began = self._clock()
            try:
                # Completed ranges still enter read(): later overlap
                # contradictions and pending saved checks remain active.
                self.read(SectorAddress(position), count, cancel)
            except PreviousReadError:
                # Invalidation clears the old overlap and its anchor.
                # The current request may not have started at all, so
                # retry it before moving the forward collection cursor.
                advance = position
            except SecureReadError:
                # The reader already saved original packets and accepted
                # portions. A discontinuous read clears its anchor unless
                # positive displacement still requires that constraint.
                # A grouped request can fail before its later blocks
                # were visited. Resume immediately after the failed block,
                # rather than skipping the rest of the requested group.
                failed = [
                    span.end // FRAMES_PER_SECTOR
                    for span in self._statistics.pending
                    if position * FRAMES_PER_SECTOR < span.end
                ]
                if failed:
                    advance = min(advance, min(failed))
            finally:
                if timing is not None:
                    timing(requested, self._clock() - began)
            position = advance
            progress(
                source.frames
                - sum(span.frames for span in self._unresolved_saved(source, cancel))
            )

    def _unresolved_saved(
        self, source: SampleRange, cancel: CancellationToken
    ) -> tuple[SampleRange, ...]:
        assert self._saved is not None
        unresolved = []
        cursor = source.start
        for span in self._saved.accepted_ranges(source, cancel):
            if cursor < span.start:
                unresolved.append(SampleRange(cursor, span.start))
            cursor = span.end
        if cursor < source.end:
            unresolved.append(SampleRange(cursor, source.end))
        return tuple(unresolved)

    def _unresolved_work(
        self,
        source: SampleRange,
        confirmed: ConfirmedAudio,
        cancel: CancellationToken,
    ) -> tuple[SampleRange, ...]:
        """Reserve child work only for audio still unconfirmed in memory or on disk."""
        portions = list(confirmed.portions)
        for child in self._subdivided.values():
            portions.extend(child.confirmed)
        covered = [
            SampleRange(part.start, SampleFramePosition(part.start + part.frames))
            for part in portions
        ]
        if self._saved is not None:
            covered.extend(self._saved.accepted_ranges(source, cancel))

        unresolved = []
        cursor = source.start
        for span in sorted(covered, key=lambda item: item.start):
            first, last = max(source.start, span.start), min(source.end, span.end)
            if last <= first:
                continue
            if cursor < first:
                unresolved.append(SampleRange(cursor, first))
            cursor = max(cursor, last)
        if cursor < source.end:
            unresolved.append(SampleRange(cursor, source.end))
        return tuple(unresolved)

    def check_saved_audio(self, wanted: SampleRange, cancel: CancellationToken) -> None:
        """Finish interrupted parent comparisons before reusing any saved child."""

        if not self._overlap_loaded:
            if self._saved is not None:
                previous = self._saved.previous_read(self.layout.media_id, cancel)
                if previous is not None:
                    self._previous_overlap = PreviousOverlap(previous)
            self._overlap_loaded = True
        self._audit_previous(cancel)

        if self._saved is None:
            return
        for source in self._saved.pending_checks(wanted):
            cancel.check()
            previous = self._saved.previous(source, self.layout.media_id, cancel)
            if previous is None:
                continue
            anchor = None
            if source.start - OVERLAP_FRAMES >= self._available.start:
                first = SampleFramePosition(source.start - OVERLAP_FRAMES)
                preceding = self._saved.accepted(
                    SectorAddress(first // FRAMES_PER_SECTOR), SectorCount(1), cancel
                )
                if preceding is not None:
                    anchor = Anchor(first, preceding)
            candidates = self._restore_candidates(previous, anchor, cancel)
            confirmed = ConfirmedAudio(
                source, self._saved.accepted_portions(source, cancel)
            )
            self._block_baseline = self._statistics.baseline_sectors
            self._block_requested = self._statistics.requested_sectors
            self._block_started = self._clock()
            self._pending_read = previous
            try:
                result, outcome = self._assess_block(
                    confirmed, list(previous.observations), candidates, anchor, cancel
                )
                if outcome.pcm is not None:
                    recovering = self._pending_read.recovering
                    self._complete_read(outcome.pcm, frozenset(), defer_delivery=True)
                    if recovering:
                        self._statistics.recovered_block(source)
            finally:
                if self._pending_read is not None:
                    self._save_read_history(self._pending_read)
                    self._pending_read = None

            if (
                outcome.pcm is None
                and result.ordering_required
                and source.frames > FRAMES_PER_SECTOR
                and previous.attempts >= RECOVERY_ROUND
                and self._work.remaining(source, self._settings.quality.attempts)
            ):
                # Finishing a pending check must also preserve its next reading
                # decision. Delaying subdivision would spend the remaining quota
                # on commands that the completed check already rejected.
                current = self._saved.previous(source, self.layout.media_id, cancel)
                assert current is not None
                self._split_read(
                    BlockHistory(
                        reading=current,
                        seen=frozenset(),
                        restored=True,
                        confirmed=confirmed.portions,
                    )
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

        if self._end != sector_position(start) and not self._position_disputed:
            self._anchor = None

        try:
            self.check_saved_audio(
                SampleRange(
                    sector_position(start),
                    sector_position(SectorAddress(start + count)),
                ),
                cancel,
            )
            return self._read_audio(start, count, cancel)
        except PreviousReadLimit:
            try:
                self._reject_previous()
            finally:
                self._retain_collected()
            raise
        except BaseException:
            self._retain_collected()
            raise

    def _read_audio(
        self,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
    ) -> ReadBlock:
        output = bytearray()
        position = start
        self._group_control_reported = False
        self._clean_group_observation = None
        group_started = self._clock()
        self._collect_group(start, count, cancel)

        while position < start + count:
            cancel.check()
            self._completed_read = None
            amount = self._block_size(position, start + count - position)
            pcm = self._take_confirmed(position, amount, cancel)
            reused = False
            if pcm is None and self._saved is not None:
                pcm = self._saved.accepted(position, amount, cancel)
                reused = pcm is not None
            if pcm is None:
                try:
                    pcm = self._read_block(position, amount, cancel)
                except SmallerRead as smaller:
                    self._split_read(smaller.history)
                    continue
            elif reused:
                if len(pcm) != amount * FRAMES_PER_SECTOR * 4:
                    raise ValueError("Saved read has the wrong sample count")
                if self._prepared_source is None and self._count_reuse:
                    self._statistics.reused_frames += len(pcm) // 4
                self._restore_completed(position, amount, pcm, cancel)

            output.extend(pcm)
            delivered = SampleRange(
                sector_position(position),
                sector_position(SectorAddress(position + amount)),
            )
            retained_tail = None
            if self._completed_read is not None:
                retained_tail = SampleRange(
                    SampleFramePosition(delivered.end - OVERLAP_FRAMES),
                    delivered.end,
                )
            elif self._previous_overlap is not None:
                retained_tail = self._previous_overlap.previous.source
            self._statistics.delivered_block(delivered, retained_tail)
            self._end = sector_position(SectorAddress(position + amount))
            tail_frames = min(OVERLAP_FRAMES, len(pcm) // 4)
            self._anchor = Anchor(
                SampleFramePosition(self._end - tail_frames), pcm[-tail_frames * 4 :]
            )
            position = SectorAddress(position + amount)

        if (
            self._clean_group_observation is not None
            and not self._group_control_reported
        ):
            assert self._observe is not None
            self._observe(
                replace(
                    self._clean_group_observation,
                    source=SampleRange(
                        sector_position(start), sector_position(position)
                    ),
                    elapsed_seconds=self._clock() - group_started,
                )
            )

        # An agreement result is not itself a fresh device acquisition.
        return ReadBlock(self.layout.media_id, start, bytes(output))

    def _restore_completed(
        self,
        start: SectorAddress,
        count: SectorCount,
        pcm: bytes,
        cancel: CancellationToken,
    ) -> None:
        assert self._saved is not None
        source = SampleRange(
            sector_position(start), sector_position(SectorAddress(start + count))
        )
        self._saved.prepare_range(source, cancel)
        history = self._saved.previous(source, self.layout.media_id, cancel)
        if history is not None:
            self._pending_read = history
            self._audit_previous(cancel)
            self._complete_read(pcm, frozenset())

    def _take_confirmed(
        self, start: SectorAddress, count: SectorCount, cancel: CancellationToken
    ) -> bytes | None:
        child = self._subdivided.get(start)
        if child is None or child.accepted_pcm is None:
            return None

        frames = count * FRAMES_PER_SECTOR
        if frames > child.reading.source.frames:
            raise ValueError("Confirmed child does not cover the requested block")
        if not self._audit_previous(cancel, wait_for_reads=True):
            return None
        self._pending_read = replace(
            child.reading,
            source=SampleRange(
                child.reading.source.start,
                SampleFramePosition(child.reading.source.start + frames),
            ),
        )
        if self._saved is not None:
            self._saved.prepare_range(self._pending_read.source, cancel)
        pcm = child.accepted_pcm[: frames * 4]
        self._complete_read(pcm, child.seen)
        del self._subdivided[start]
        if frames < child.reading.source.frames:
            remaining = SampleRange(
                sector_position(SectorAddress(start + count)), child.reading.source.end
            )
            self._subdivided[start + count] = replace(
                child,
                reading=replace(
                    child.reading, source=remaining, unresolved=(remaining,)
                ),
                confirmed=clip_portions(child.confirmed, remaining),
            )
        return pcm

    def _block_size(self, start: SectorAddress, remaining: int) -> SectorCount:
        amount = self._windows.block_size(start, min(self._block_limit, remaining))
        span = SampleRange(
            sector_position(start),
            sector_position(SectorAddress(start + amount)),
        )
        boundaries = [
            position
            for item in self._subdivided.values()
            for position in (item.reading.source.start, item.reading.source.end)
            if span.start < position < span.end
        ]
        if self._saved is not None:
            boundaries.extend(self._saved.pending_boundaries(span))
        boundaries.extend(self._work.boundaries(span))
        if boundaries:
            first = min(boundaries)
            if first % FRAMES_PER_SECTOR:
                raise ValueError("Saved read boundary is not sector aligned")
            amount = SectorCount((first - span.start) // FRAMES_PER_SECTOR)
        return amount

    def _split_read(self, history: BlockHistory) -> None:
        children = []
        for child in subdivide(history):
            if child.accepted_pcm is not None:
                child = replace(
                    child,
                    reading=replace(
                        child.reading, unresolved=(), check_after_reads=None
                    ),
                )
            children.append(child)
        self._subdivided.update(
            (child.reading.source.start // FRAMES_PER_SECTOR, child)
            for child in children
        )
        self._statistics.pending = tuple(
            child.reading.source for child in children if child.accepted_pcm is None
        )
        if self._saved is not None:
            # _read_block saved the complete parent before returning control.
            # Publish all children together, with the same consumed quota and
            # original packet records, before any smaller command can start.
            self._saved.subdivide(
                history.reading.source,
                tuple(child.reading.source for child in children),
                CancellationToken(),
                check_after_reads=next(
                    (
                        child.reading.check_after_reads
                        for child in children
                        if child.accepted_pcm is None
                    ),
                    None,
                ),
            )
        for child in children:
            if child.accepted_pcm is None:
                continue
            self._statistics.recovered_block(child.reading.source)
            self._save_read_history(child.reading)

    def _retain_collected(self) -> None:
        if self._saved is None:
            return
        self._save_previous()

        for item in self._subdivided.values():
            self._save_read_history(item.reading)
        if self._checkpoint is not None:
            return

        # Normal jobs keep each bounded group in memory and save accepted PCM
        # once. On interruption, retain all acquired later blocks for Resume;
        # the block being assessed is already saved by _read_block's finally.
        for read in self._collected.values():
            if read.packets:
                self._save_read_history(read.pending())

    def _seen_reads(self, source: SampleRange) -> set[int]:
        """Keep live identities across subdivision and saved-history revisits."""
        seen = self._live_read_ids.get(source, set())
        for previous, identifiers in self._live_read_ids.items():
            if previous.start < source.end and source.start < previous.end:
                seen.update(identifiers)
        if self._previous_overlap is not None:
            previous = self._previous_overlap.previous.source
            if previous.start < source.end and source.start < previous.end:
                seen.update(self._previous_overlap.live_ids)
        # A grouped acquisition can supply disjoint target packets with one ID.
        # Scope reuse to overlapping logical audio, not the shared work owner.
        # Saved observations have session-local remapped IDs and never enter here.
        self._live_read_ids[source] = seen
        return seen

    def _collect_group(
        self, start: SectorAddress, count: SectorCount, cancel: CancellationToken
    ) -> None:
        if (
            self._subdivided
            or not isinstance(self._session, GroupReadSession)
            or self._session.group_read_limit < 2
        ):
            return
        reads = []
        position = start
        while position < start + count:
            amount = self._block_size(position, start + count - position)
            source = SampleRange(
                sector_position(position),
                sector_position(SectorAddress(position + amount)),
            )
            if self._saved is not None:
                if self._saved.accepted(position, amount, cancel) is not None:
                    return
                self._saved.prepare_range(source, cancel)
                if (
                    self._saved.previous(source, self.layout.media_id, cancel)
                    is not None
                ):
                    return
            if (
                self._work.remaining(source, self._attempt_limit)
                < self._settings.clean_reads
            ):
                return
            reads.append(
                CollectedRead(
                    source=source,
                    windows=self._windows.for_block(position, amount),
                    seen=self._seen_reads(source),
                )
            )
            if len(reads) > min(8, self._session.group_read_limit):
                return
            position = SectorAddress(position + amount)
        if not 2 <= len(reads) <= min(8, self._session.group_read_limit):
            return
        required: dict[SampleRange, int] = {}
        for read in reads:
            owner = self._work.owner(read.source).source
            required[owner] = required.get(owner, 0) + self._settings.clean_reads
        if any(
            count > self._work.remaining(owner, self._attempt_limit)
            for owner, count in required.items()
        ):
            return
        try:
            for sweep in range(self._settings.clean_reads):
                validate_read_group(
                    tuple(read.windows[sweep % len(read.windows)] for read in reads)
                )
        except ValueError:
            # Restricted starts at disc edges use the existing single-block path.
            return
        if self._previous_overlap is not None:
            self._previous_overlap.require_room(
                tuple(
                    read.windows[sweep % len(read.windows)]
                    for sweep in range(self._settings.clean_reads)
                    for read in reads
                )
            )
        self._collected = {
            read.source.start // FRAMES_PER_SECTOR: read for read in reads
        }

        def checkpoint(read: CollectedRead) -> None:
            self._pending_read = read.pending()
            # Collection records each packet's work immediately. A snapshot
            # must not add that work a second time while comparison is pending.
            self._block_baseline = self._statistics.baseline_sectors
            self._block_requested = self._statistics.requested_sectors
            self._block_started = self._clock() - read.seconds
            self._save_checkpoint()

        def started(read: CollectedRead, request: ReadRequest) -> None:
            self._work.charge(read.source, self._attempt_limit, cancel)
            if self._previous_overlap is not None:
                self._previous_overlap.started(request)
            baseline = 0
            if not read.baseline_sectors:
                read.baseline_sectors = sum(
                    read.windows[i % len(read.windows)].count
                    for i in range(self._settings.clean_reads)
                )
                self._statistics.baseline_sectors += read.baseline_sectors
                baseline = read.baseline_sectors
            self._statistics.attempts += 1
            self._statistics.requested_sectors += request.count
            if self._effort is not None:
                self._effort(
                    ReadEffort(
                        source=read.source,
                        baseline_sectors=baseline,
                        requested_sectors=request.count,
                    )
                )
            checkpoint(read)

        def finished(
            read: CollectedRead,
            request: ReadRequest,
            packet: ReadBlock | None,
            error: BaseException | None,
        ) -> bool:
            before_errors = self._statistics.read_errors
            before_nonfresh = self._statistics.nonfresh_reads
            before_c2 = self._statistics.c2_marked_frames
            try:
                if packet is not None:
                    read.packets[-1] = self._validate_acquisition(
                        packet, request.start, request.count, read.seen, cancel
                    )
                    if self._previous_overlap is not None:
                        self._previous_overlap.received(read.packets[-1])
                elif error is not None and retryable_read_failure(error):
                    self._statistics.read_errors += 1
                    if isinstance(error, CachePreparationError):
                        self._statistics.cache_read_errors += 1
            finally:
                errors = self._statistics.read_errors - before_errors
                read.read_errors += errors
                if errors:
                    failures = (
                        read.cache_failed_attempts
                        if isinstance(error, CachePreparationError)
                        else read.failed_attempts
                    )
                    failures.add(len(read.packets))
                read.nonfresh_reads += self._statistics.nonfresh_reads - before_nonfresh
                read.c2_marked_frames += self._statistics.c2_marked_frames - before_c2
                checkpoint(read)
            return read.packets[-1] is not None

        collect(
            self._session,
            tuple(reads),
            cancel,
            clean_reads=self._settings.clean_reads,
            bypass_cache=self._settings.bypass_cache
            and self._drive.supports_cache_bypass,
            c2=self._settings.use_c2,
            started=started,
            finished=finished,
            clock=self._clock,
        )
        self._pending_read = None

    def _read_block(
        self,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
    ) -> bytes:
        collected = self._collected.get(start)
        baseline = self._statistics.baseline_sectors
        requested = self._statistics.requested_sectors
        self._block_baseline = baseline
        self._block_requested = requested
        self._block_started = self._clock() - (collected.seconds if collected else 0.0)
        try:
            return self._recover_block(start, count, cancel)
        finally:
            self._replaying = False
            if collected is not None:
                if self._pending_read is not None and self._pending_read.attempts < len(
                    collected.packets
                ):
                    self._pending_read = collected.pending()
                self._collected.pop(start, None)
            if self._saved is not None and self._pending_read is not None:
                # Checkpoint completed observations even when cancellation stops
                # the next command; a later retry must not reset its budget.
                self._save_read_history(self._pending_read)
                self._pending_read = None
            if self._effort is not None:
                self._effort(
                    ReadEffort(
                        source=SampleRange(
                            sector_position(start),
                            sector_position(SectorAddress(start + count)),
                        ),
                        baseline_sectors=self._statistics.baseline_sectors - baseline,
                        requested_sectors=self._statistics.requested_sectors
                        - requested,
                    )
                )

    def _recover_block(
        self,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
    ) -> bytes:
        span = SampleRange(
            sector_position(start), sector_position(SectorAddress(start + count))
        )
        self._statistics.pending = (span,)
        windows = self._windows.for_block(start, count)
        recovery_windows = self._windows.for_recovery(start, count)
        collected = self._collected.get(start)
        if collected is None or not collected.baseline_sectors:
            self._statistics.baseline_sectors += sum(
                windows[index % len(windows)].count
                for index in range(self._settings.clean_reads)
            )

        if (
            len({window.start for window in windows}) < 3
            or len({window.start + window.count for window in windows}) < 3
        ):
            self._statistics.limited_block(span)

        candidates: list[Candidate] = []
        observations: list[ReadBlock] = []
        seen = self._seen_reads(span)
        recovery = False
        outcome = ReadAgreement(
            None,
            (SampleRange(SampleFramePosition(0), SampleFramePosition(span.frames)),),
        )
        limit = self._attempt_limit
        started = self._clock()
        before_errors = self._statistics.read_errors - (
            collected.read_errors if collected else 0
        )
        before_cache_errors = self._statistics.cache_read_errors - (
            len(collected.cache_failed_attempts) if collected else 0
        )
        before_alignment = self._statistics.alignment_rejections
        before_c2 = self._statistics.c2_marked_frames - (
            collected.c2_marked_frames if collected else 0
        )
        before_nonfresh = self._statistics.nonfresh_reads - (
            collected.nonfresh_reads if collected else 0
        )
        history = self._subdivided.pop(start, None)
        if history is not None and history.progress is not None:
            # Child attempts already include the failed parent. Keep command
            # counters and elapsed work on that same basis for the speed trial;
            # global statistics still count each actual command only once.
            inherited = history.progress
            started -= inherited.elapsed_seconds
            before_errors -= inherited.read_errors
            before_cache_errors -= inherited.cache_read_errors
            before_alignment -= inherited.alignment_failures
            before_c2 -= inherited.c2_marked_frames
            before_nonfresh -= inherited.nonfresh_reads
        previous = history.reading if history is not None else None
        if previous is None and self._saved is not None and collected is None:
            self._saved.prepare_range(span, cancel)
            previous = self._saved.previous(span, self.layout.media_id, cancel)
        restored = history.restored if history is not None else previous is not None
        portions = history.confirmed if history is not None else ()
        if history is None and self._saved is not None:
            portions = self._saved.accepted_portions(span, cancel)
        confirmed = ConfirmedAudio(span, portions)
        first_attempt = 1
        if previous is not None:
            observations.extend(previous.observations)
            if history is not None:
                seen.update(history.seen)
            candidates = self._restore_candidates(previous, self._anchor, cancel)
            first_attempt = previous.attempts + 1
            recovery = previous.recovering
            self._statistics.baseline_sectors -= sum(
                windows[index % len(windows)].count
                for index in range(self._settings.clean_reads)
            )
        owner = self._work.owner(span)
        # Earlier children have had their turn in this traversal. Divide the
        # remaining allowance among this child and the still-unvisited suffix.
        pending_source = SampleRange(span.start, owner.source.end)
        unresolved = self._unresolved_work(pending_source, confirmed, cancel)
        allowance = self._work.allowance(span, self._attempt_limit, unresolved)
        replay = max(0, len(collected.packets) - first_attempt + 1) if collected else 0
        limit = first_attempt - 1 + replay + allowance
        self._pending_read = UnresolvedRead(
            source=span,
            attempts=first_attempt - 1,
            observations=tuple(observations),
            unresolved=(span,),
            check_after_reads=(
                previous.check_after_reads if previous is not None else None
            ),
            rejected_rounds=previous.rejected_rounds if previous is not None else 0,
            inherited_reads=previous.inherited_reads if previous is not None else 0,
            position_disputed=self._position_disputed,
            recovering=recovery,
            cache_read_errors=previous.cache_read_errors if previous is not None else 0,
            needs_following_context=(
                previous.needs_following_context if previous is not None else False
            ),
        )

        progress = ReadProgress(
            span,
            self._anchor,
            align_reads=self._align_reads,
            inherited_reads=self._pending_read.inherited_reads,
        )
        self._check_clean(candidates, cancel)
        recovery = self._pending_read.recovering
        if (
            previous is not None
            and recovery
            and self._pending_read.check_after_reads is None
        ):
            # Cancellation may precede the early scheduling decision. Reconsider
            # retained evidence before another command can change its majority.
            retained = assess_reads(
                candidates,
                span.frames,
                RECOVERY_AGREEMENTS,
                cancel,
                unplaced_reads=len(observations) - len(candidates),
            )
            if (
                retained.comparison_pcm is not None
                and not retained.has_conflicts
                and (
                    self._previous_overlap is None
                    or not self._previous_overlap.has_unplaced_reads(cancel)
                )
            ):
                self._pending_read = replace(
                    self._pending_read, check_after_reads=len(observations)
                )
                self._save_checkpoint()
        pending_check = self._pending_read.check_after_reads
        if (
            (
                first_attempt > limit
                and self._attempt_limit == self._settings.quality.attempts
            )
            or (pending_check is not None and len(observations) >= pending_check)
            or (
                previous is not None
                and not recovery
                and len(candidates) >= self._settings.clean_reads
            )
        ):
            # Finish an interrupted comparison before spending another attempt.
            # Resume also reassesses exhausted originals with the current
            # reconstruction code. The acquisition limit remains unchanged.
            # Cancellation leaves the reached marker intact until this completes.
            repaired, outcome = self._assess_block(
                confirmed,
                observations,
                candidates,
                self._anchor,
                cancel,
            )
            self._pending_read = replace(
                self._pending_read,
                assessed=(
                    not self._work.remaining(span, self._settings.quality.attempts)
                    and self._pending_read.recovering
                ),
            )
            recovery = self._pending_read.recovering
            if outcome.pcm is not None and not self._audit_previous(
                cancel, wait_for_reads=first_attempt <= limit
            ):
                recovery = True
                self._pending_read = replace(self._pending_read, recovering=True)
                outcome = ReadAgreement(
                    None,
                    (
                        SampleRange(
                            SampleFramePosition(0), SampleFramePosition(span.frames)
                        ),
                    ),
                )
            if outcome.pcm is not None:
                self._position_disputed = False
                self._complete_read(outcome.pcm, frozenset(seen))
                cancel.check()
                if recovery:
                    self._statistics.recovered_block(span)
                self._statistics.pending = ()
                return outcome.pcm
            if (
                repaired.ordering_required
                and count > 1
                and first_attempt > RECOVERY_ROUND
                and self._work.remaining(span, self._settings.quality.attempts)
            ):
                raise SmallerRead(
                    BlockHistory(
                        reading=self._pending_read,
                        seen=frozenset(seen),
                        restored=restored,
                        progress=history.progress if history is not None else None,
                        confirmed=confirmed.portions,
                    ),
                )

        observation: ReadObservation | None = None
        for attempt in range(first_attempt, limit + 1):
            cancel.check()
            self._replaying = collected is not None and attempt <= len(
                collected.packets
            )
            commands = recovery_windows if self._position_disputed else windows
            window_index = attempt - 1
            if (
                recovery
                and self._pending_read.needs_following_context
                and bool(confirmed.portions)
                and (previous is not None or attempt > self._settings.clean_reads)
                and len(observations) == attempt - 1
                and attempt % CONTEXT_READ_INTERVAL == 0
            ):
                # Missing usable originals require the ordinary smaller-command
                # path. Context must not enlarge a failed ancestor's request;
                # the saved attempts/originals keep this choice across Resume.
                # One contextual request follows each ordinary three-window
                # cycle. After 16 unusable parent reads, High still has 36
                # small requests left, enough for its unchanged 33-of-64 vote.
                commands = recovery_windows
                window_index = attempt // CONTEXT_READ_INTERVAL - 1
            window = commands[window_index % len(commands)]
            if not self._replaying:
                self._work.charge(span, self._attempt_limit, cancel)
                if self._previous_overlap is not None:
                    self._previous_overlap.started(window)
                self._statistics.attempts += 1
                self._statistics.requested_sectors += window.count
            self._pending_read = replace(self._pending_read, attempts=attempt)
            self._save_checkpoint()
            if self._replaying:
                assert collected is not None
                block = collected.packets[attempt - 1]
                acquisition_failed = attempt in collected.failed_attempts
                cache_failed = attempt in collected.cache_failed_attempts
                if block is not None and block.acquisition_id is not None:
                    seen.add(block.acquisition_id)
            else:
                errors = self._statistics.read_errors
                cache_errors = self._statistics.cache_read_errors
                block = self._acquire(window.start, window.count, seen, cancel)
                cache_failed = self._statistics.cache_read_errors > cache_errors
                acquisition_failed = (
                    self._statistics.read_errors > errors and not cache_failed
                )
            if cache_failed:
                self._pending_read = replace(
                    self._pending_read,
                    cache_read_errors=self._pending_read.cache_read_errors + 1,
                )
            candidate = None
            disagreement = False
            ordering_rejected = False
            ordering_check = None

            if block is not None:
                if self._previous_overlap is not None:
                    self._previous_overlap.received(block, collected=self._replaying)
                if restored:
                    block = replace(block, acquisition_id=len(observations) + 1)
                observations.append(block)
                candidate = self._align(block, span, cancel)
                self._pending_read = replace(
                    self._pending_read, observations=tuple(observations)
                )
            checkpoint_due = attempt % RECOVERY_ROUND == 0 or attempt == limit
            if checkpoint_due:
                # Record the periodic obligation before cancellable diagnostics.
                self._pending_read = replace(
                    self._pending_read, check_after_reads=len(observations)
                )
            if candidate is not None:
                disagreement = bool(candidates) and candidate.pcm != candidates[-1].pcm
                read_problem = (
                    candidate.shift != 0
                    or candidate.partial_overlap
                    or candidate.has_c2
                )
                candidates.append(candidate)
            else:
                read_problem = not cache_failed
            recovery |= read_problem or disagreement
            self._pending_read = replace(self._pending_read, recovering=recovery)
            pending_check = self._pending_read.check_after_reads
            check_due = pending_check is not None and len(observations) >= pending_check

            clean = self._check_clean(candidates, cancel)
            recovery = self._pending_read.recovering
            assessment = None
            if recovery or self._observe is not None or checkpoint_due or check_due:
                progress.align_reads = self._align_reads
                assessment = progress.assess(
                    block,
                    candidate,
                    observations,
                    candidates,
                    RECOVERY_AGREEMENTS if recovery else self._settings.clean_reads,
                    cancel,
                    recovering=recovery,
                    accepted_pcm=clean.pcm if clean is not None else None,
                )
            early_comparison = (
                recovery
                and block is not None
                and assessment is not None
                and assessment.comparison_pcm is not None
                and not assessment.has_conflicts
                and progress.needs_comparison(
                    assessment.comparison_pcm,
                    len(observations),
                    RECOVERY_AGREEMENTS,
                    assessment.minimum_support,
                )
                and (
                    self._previous_overlap is None
                    or not self._previous_overlap.has_unplaced_reads(cancel)
                )
            )
            comparison_due = early_comparison or checkpoint_due
            if comparison_due:
                # Early and periodic comparisons have the same durable marker.
                # Resume must finish them before newer reads can hide a conflict.
                self._pending_read = replace(
                    self._pending_read, check_after_reads=len(observations)
                )
            self._save_checkpoint()
            if clean is not None:
                outcome = clean
            elif comparison_due or check_due:
                repaired, outcome = self._assess_block(
                    confirmed,
                    observations,
                    candidates,
                    self._anchor,
                    cancel,
                )
                ordering_check = repaired
                assert assessment is not None
                progress.compared(
                    repaired,
                    len(observations),
                    RECOVERY_AGREEMENTS,
                    assessment.comparison_pcm,
                    assessment.minimum_support,
                )
                ordering_rejected = (
                    outcome.pcm is None
                    and repaired.ordering_required
                    and attempt >= RECOVERY_ROUND
                )

            if outcome.pcm is not None and not self._audit_previous(
                cancel, wait_for_reads=attempt < limit
            ):
                recovery = True
                self._pending_read = replace(self._pending_read, recovering=True)
                outcome = ReadAgreement(
                    None,
                    (
                        SampleRange(
                            SampleFramePosition(0), SampleFramePosition(span.frames)
                        ),
                    ),
                )

            smaller = None
            if (
                outcome.pcm is None
                and (acquisition_failed or ordering_rejected)
                and count > 1
                and self._work.remaining(span, self._settings.quality.attempts)
            ):
                # Keep the smaller-request decision even at the first traversal's
                # boundary. Children share the exhausted current allowance and
                # wait for later rounds; they must not repeat the rejected parent.
                smaller = BlockHistory(
                    reading=self._pending_read,
                    seen=frozenset(seen),
                    restored=restored,
                    confirmed=confirmed.portions,
                )

            try:
                if self._progress is not None:
                    phase = RecoveryPhase.CHECKING
                    if recovery:
                        phase = (
                            RecoveryPhase.RECOVERED
                            if outcome.pcm is not None
                            else RecoveryPhase.REREADING
                        )

                    self._progress(
                        RecoveryProgress(
                            source=span,
                            attempt=self._work.owner(span).attempts,
                            limit=self._attempt_limit,
                            total_attempts=self._statistics.attempts,
                            unresolved_frames=sum(s.frames for s in outcome.unresolved),
                            phase=phase,
                        )
                    )

                if self._observe is not None:
                    assert assessment is not None
                    observation = ReadObservation(
                        source=span,
                        attempt=attempt,
                        limit=limit,
                        elapsed_seconds=self._clock() - started,
                        independent_reads=len(observations),
                        placed_reads=len(candidates),
                        minimum_support=assessment.minimum_support,
                        maximum_deficit=assessment.maximum_deficit,
                        unresolved_frames=assessment.unresolved_frames,
                        read_errors=self._statistics.read_errors - before_errors,
                        cache_read_errors=self._statistics.cache_read_errors
                        - before_cache_errors,
                        alignment_failures=self._statistics.alignment_rejections
                        - before_alignment,
                        c2_marked_frames=self._statistics.c2_marked_frames - before_c2,
                        recovering=recovery,
                        accepted=outcome.pcm is not None,
                        nonfresh_reads=self._statistics.nonfresh_reads
                        - before_nonfresh,
                        rejected_rounds=self._pending_read.rejected_rounds,
                        recent_matching_reads=progress.matching_reads,
                        ordering_unresolved=progress.ordering_unresolved,
                        pcm_disagreement=disagreement,
                        new_problem=read_problem
                        or disagreement
                        or (ordering_check is not None and outcome.pcm is None),
                    )
                    if not self._replaying:
                        self._group_control_reported |= collected is not None
                        self._observe(observation)
                    elif outcome.pcm is not None:
                        self._clean_group_observation = observation
                    elif (
                        collected is not None
                        and attempt == len(collected.packets)
                        and not self._group_control_reported
                    ):
                        self._group_control_reported = True
                        self._observe(observation)

            except JobCancelled:
                if outcome.pcm is not None:
                    self._save_cancelled_result(start, outcome.pcm, seen)
                if smaller is not None:
                    # The reconstruction has already decided to subdivide.
                    # Publish its children before cancellation exits the outer
                    # loop, even when diagnostics were interrupted midway.
                    cancel.cancel()
                    raise SmallerRead(smaller) from None
                raise

            if (
                outcome.pcm is not None
                or attempt % RECOVERY_ROUND == 0
                or attempt == limit
            ):
                self._audit_previous(cancel, wait_for_reads=attempt < limit)
            if outcome.pcm is not None:
                # A progress callback may cancel even the final acquisition.
                # Retain already checked audio for Resume without marking this
                # cancelled request complete or requiring more drive acquisitions.
                if cancel.cancelled:
                    self._save_cancelled_result(start, outcome.pcm, seen)
                cancel.check()
                self._collected.pop(start, None)
                self._statistics.pending = ()
                if recovery:
                    self._statistics.recovered_block(span)
                try:
                    self._record_checkpoint()
                except JobCancelled:
                    self._save_cancelled_result(start, outcome.pcm, seen)
                    raise
                self._complete_read(outcome.pcm, frozenset(seen))
                self._position_disputed = False
                cancel.check()

                return outcome.pcm

            if smaller is not None:
                # Both children retain every packet and spent attempt. Their
                # recovery checks cannot restart the clean-read fast path.
                raise SmallerRead(replace(smaller, progress=observation))
            cancel.check()

        self._statistics.unresolved = tuple(
            s.shifted(SampleFrameOffset(span.start)) for s in outcome.unresolved
        )
        self._pending_read = replace(
            self._pending_read,
            unresolved=self._statistics.unresolved or (span,),
            assessed=(
                not self._work.remaining(span, self._settings.quality.attempts)
                and self._pending_read.recovering
            ),
        )
        if self._saved is not None and candidates:
            self._save_previous()
            # Keep one actual observed candidate for a later database check.
            # It is never returned by this read or admitted to secure voting.
            candidate = min(
                candidates,
                key=lambda item: (
                    sum(bool(flag) for flag in item.c2) if item.c2 is not None else 0
                ),
            )
            self._saved.save(
                start,
                candidate.pcm,
                cancel,
                unresolved=self._statistics.unresolved or (span,),
            )
        raise SecureReadError(self.report)

    def _keep_confirmed(
        self, confirmed: ConfirmedAudio, result: Reconstruction
    ) -> ReadAgreement:
        self._statistics.conflicting_block(
            confirmed.source, result.agreement.conflicting_ranges
        )
        self._statistics.conflicting_block(
            confirmed.source, result.agreement.ordering_conflicts, ordering=True
        )
        self._save_previous()
        try:
            changes = confirmed.update(result.agreement)
        except ConflictingAudio:
            if result.agreement.pcm is not None:
                return self._replace_complete(confirmed, result)
            # Discard both this result and the earlier acceptance for this
            # request. Recovery may continue within the remaining read budget;
            # Resume cannot reuse contradicted PCM if its placement is later lost.
            confirmed.portions = ()
            assert self._pending_read is not None
            self._pending_read = replace(
                self._pending_read,
                unresolved=(confirmed.source,),
                # If publication stops between saving this history and removing
                # the old PCM, Resume must repeat this check before another read.
                check_after_reads=len(self._pending_read.observations),
            )
            self._statistics.discard_source(confirmed.source)
            rejected = replace(
                self._pending_read,
                check_after_reads=None,
                needs_following_context=False,
            )
            if self._saved is not None:
                self._save_read_history(self._pending_read)
                # The store publishes removal and the cleared comparison marker
                # together. If its callback fails, that durable state must remain
                # authoritative instead of finally restoring the old marker.
                self._pending_read = None
                self._saved.invalidate_accepted(confirmed.source, CancellationToken())
            self._pending_read = rejected
            return confirmed.agreement()

        for source in changes.withdrawn:
            self._statistics.discard_source(source)
        if changes.added or changes.withdrawn:
            self._statistics.reconstructed_block(
                clip_sources(result.sources, changes.added)
            )
            assert self._pending_read is not None
            pending = replace(
                self._pending_read,
                check_after_reads=len(self._pending_read.observations),
            )
            self._pending_read = pending
            if result.agreement.pcm is not None:
                return confirmed.agreement()
            # Originals and spent attempts precede coverage publication. A
            # stopped publication must either replay this check or expose its
            # complete new coverage, never the union of two partial checks.
            try:
                self._record_checkpoint()
            finally:
                if self._saved is not None:
                    self._save_read_history(pending)
                    if changes.withdrawn:
                        self._pending_read = None
                        self._saved.replace_confirmed(
                            confirmed.source,
                            confirmed.portions,
                            CancellationToken(),
                        )
                        self._pending_read = replace(pending, check_after_reads=None)
                    else:
                        self._saved.save_confirmed(changes.added, CancellationToken())
        return confirmed.agreement()

    def _replace_complete(
        self, confirmed: ConfirmedAudio, result: Reconstruction
    ) -> ReadAgreement:
        pcm = result.agreement.pcm
        assert pcm is not None and self._pending_read is not None
        if len(pcm) != confirmed.source.frames * 4 or result.agreement.unresolved:
            raise ValueError("Replacement must cover the complete requested audio")

        # Earlier partial PCM is a cached result, never another observation or
        # a veto over a complete check of every retained original acquisition.
        pending = replace(
            self._pending_read,
            check_after_reads=len(self._pending_read.observations),
            needs_following_context=False,
        )
        self._pending_read = pending
        self._statistics.discard_source(confirmed.source)
        self._statistics.reconstructed_block(result.sources)
        confirmed.portions = ()
        confirmed.update(result.agreement)
        return result.agreement

    def _save_checkpoint(self) -> None:
        if self._replaying or self._checkpoint is None:
            return

        self._save_previous()
        self._record_checkpoint()
        if self._saved is not None and self._pending_read is not None:
            self._save_read_history(self._pending_read)

    def _save_cancelled_result(
        self, start: SectorAddress, pcm: bytes, seen: set[int]
    ) -> None:
        if self._saved is None or self._pending_read is None:
            return
        # Complete the bounded in-memory audit before replacing its context.
        # No further device acquisitions occur during cancellation cleanup.
        self._audit_previous(CancellationToken())
        self._complete_read(pcm, frozenset(seen))

    def _complete_read(
        self, pcm: bytes, seen: frozenset[int], *, defer_delivery: bool = False
    ) -> None:
        assert self._pending_read is not None
        self._statistics.checked_clean |= not self._pending_read.recovering
        pending = replace(
            self._pending_read,
            unresolved=(),
            check_after_reads=len(self._pending_read.observations),
            needs_following_context=False,
        )
        self._pending_read = pending
        if (
            self._statistics.conflicting_reads.ranges
            or self._statistics.conflicting_order.ranges
        ):
            self._record_checkpoint()
        self._save_read_history(pending)

        if defer_delivery:
            assert self._saved is not None
            self._pending_read = None
            portions = (PcmBlock(pending.source.start, pcm, observed=True),)
            # Preflight can finish several future ranges. Keep their originals
            # until each is delivered and becomes the active overlap context.
            self._saved.replace_confirmed(
                pending.source, portions, CancellationToken(), settle=False
            )
            self._subdivided[pending.source.start // FRAMES_PER_SECTOR] = BlockHistory(
                reading=replace(pending, check_after_reads=None),
                seen=seen,
                restored=True,
                confirmed=portions,
            )
            return

        self._completed_read = pending
        self._previous_overlap = PreviousOverlap.completed(
            pending, pcm, seen, OVERLAP_FRAMES
        )
        self._save_previous()

        # Any interruption before publication leaves the originals and due-check
        # marker. Afterwards both accepted PCM and its completed tail history are
        # durable. Never restore the old pending marker after publication.
        self._pending_read = None
        if self._saved is not None:
            self._saved.replace_complete(pending.source, pcm, CancellationToken())

    def _save_read_history(self, reading: UnresolvedRead) -> None:
        if self._saved is None:
            return
        # A durable current history must never precede the overlap observations
        # that may invalidate already accepted audio. This also applies without
        # the optional progress/checkpoint callback.
        self._save_previous()
        self._saved.failed(
            replace(
                reading,
                position_disputed=reading.position_disputed or self._position_disputed,
            ),
            CancellationToken(),
        )

    def _save_previous(self) -> None:
        if self._previous_overlap is None:
            return
        self._seen_reads(self._previous_overlap.previous.source)
        if self._saved is not None:
            self._saved.save_previous_read(
                self._previous_overlap.previous, CancellationToken()
            )

    def _audit_previous(
        self, cancel: CancellationToken, *, wait_for_reads: bool = False
    ) -> bool:
        previous = self._previous_overlap
        if previous is None:
            return True
        result = previous.check(cancel)
        self._statistics.conflicting_block(
            previous.previous.source, previous.conflicting_ranges
        )
        self._statistics.conflicting_block(
            previous.previous.source, previous.ordering_conflicts, ordering=True
        )
        if result == OverlapResult.UNCHANGED:
            return True

        # Additional observations must enter the ordinary current-block loop,
        # including its placement checks, quotas, cancellation and speed policy.
        # A separate predecessor read loop could hide new disagreements in the
        # current block even though those same packets covered both ranges.
        if wait_for_reads and result == OverlapResult.UNCONFIRMED:
            return False
        self._reject_previous()
        return False

    def _reject_previous(self) -> None:
        previous = self._previous_overlap
        assert previous is not None
        source = previous.previous.source
        self._position_disputed |= bool(previous.ordering_conflicts)
        self._statistics.discard_source(source)
        self._statistics.unresolved = (source,)
        self._save_previous()
        # Once the original reads are saved, an interrupted invalidation must not
        # overwrite the store's completed transaction from the outer finally.
        self._previous_overlap = None
        if self._saved is not None:
            self._saved.reject_previous_read(
                previous.previous,
                CancellationToken(),
                position_disputed=self._position_disputed,
            )
        self._anchor = None
        raise PreviousReadError(self.report)

    def _record_checkpoint(self) -> None:
        if self._checkpoint is not None and self._pending_read is not None:
            self._checkpoint(
                self.report,
                ReadEffort(
                    source=self._pending_read.source,
                    baseline_sectors=self._statistics.baseline_sectors
                    - self._block_baseline,
                    requested_sectors=self._statistics.requested_sectors
                    - self._block_requested,
                ),
                self._clock() - self._block_started,
            )

    def _acquire(
        self,
        start: SectorAddress,
        count: SectorCount,
        seen: set[int],
        cancel: CancellationToken,
    ) -> ReadBlock | None:
        try:
            block = self._session.read(
                start,
                count,
                cancel,
                bypass_cache=self._settings.bypass_cache
                and self._drive.supports_cache_bypass,
                c2=self._settings.use_c2,
            )
        except DeviceError as error:
            if not retryable_read_failure(error):
                raise

            self._statistics.read_errors += 1
            if isinstance(error, CachePreparationError):
                self._statistics.cache_read_errors += 1
            return None

        return self._validate_acquisition(block, start, count, seen, cancel)

    def _validate_acquisition(
        self,
        block: ReadBlock,
        start: SectorAddress,
        count: SectorCount,
        seen: set[int],
        cancel: CancellationToken,
    ) -> ReadBlock | None:

        cancel.check()

        # A failed acquisition can be retried; a response for the wrong address
        # or medium violates the adapter requirements and must abort immediately.
        try:
            validate_read(block, start, count, self.layout.media_id)
        except ShortReadError:
            self._statistics.read_errors += 1
            return None

        if self._settings.use_c2 and (
            block.c2_masks is None
            or not valid_masks(block.c2_masks, len(block.pcm) // 4)
        ):
            raise DeviceError(
                DeviceErrorCode.UNSUPPORTED,
                "Source did not provide valid C2 byte masks",
            )

        if not self._settings.use_c2:
            block = replace(block, c2_masks=None)

        if (
            not block.fresh
            or block.acquisition_id is None
            or block.acquisition_id in seen
        ):
            self._statistics.nonfresh_reads += 1
            return None

        seen.add(block.acquisition_id)
        self._statistics.independent_reads += 1

        if block.c2_masks is not None:
            self._statistics.c2_marked_frames += len(
                block.c2_masks
            ) - block.c2_masks.count(0)

        return block

    def _align(
        self,
        block: ReadBlock,
        wanted: SampleRange,
        cancel: CancellationToken,
    ) -> Candidate | None:
        if self._position_disputed and self._anchor is None:
            self._statistics.alignment_rejections += 1
            return None
        if displaced_overlap(block, self._anchor, cancel):
            # Positive displacement invalidates nominal starts beyond a gap.
            # Keep the last accepted anchor until actual anchored recovery
            # succeeds; later raw packets can still be captured and retained.
            self._position_disputed = True
            if not self._settings.align_reads:
                self._statistics.alignment_rejections += 1
                return None

        candidate = align_read(
            block,
            wanted,
            self._anchor if self._align_reads else None,
            MAXIMUM_SHIFT,
            cancel,
        )

        if candidate is None:
            self._statistics.alignment_rejections += 1
        elif candidate.shift:
            self._statistics.shifted_reads += 1

        if candidate is not None and candidate.partial_overlap:
            self._statistics.partial_overlap_reads += 1

        return candidate
