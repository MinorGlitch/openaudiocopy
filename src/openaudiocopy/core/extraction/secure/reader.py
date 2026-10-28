"""Bounded independent rereads behind the ordinary addressed-reading contract."""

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
    RECOVERY_ROUND,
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

from ..sequential import ShortReadError, validate_read
from .alignment import Anchor, Candidate, align_read
from .consensus import Consensus, compare_reads
from .reconstruction import reconstruct
from .windows import ReadWindows

OVERLAP_FRAMES = FRAMES_PER_SECTOR
MAXIMUM_SHIFT = FRAMES_PER_SECTOR
RECOVERY_AGREEMENTS = 6
MAX_RECORDED_SPANS = 4096


class SecureReadError(DeviceError):
    def __init__(self, report: RecoveryReport) -> None:
        super().__init__(
            DeviceErrorCode.UNRESOLVED,
            "Independent reads could not resolve all requested audio",
        )

        self.report = report


@dataclass(slots=True)
class _Evidence:
    attempts: int = 0
    independent_reads: int = 0
    nonfresh_reads: int = 0
    read_errors: int = 0
    c2_marked_frames: int = 0
    shifted_reads: int = 0
    alignment_rejections: int = 0
    partial_overlap_reads: int = 0
    recovered: list[SampleRange] = field(default_factory=list)
    boundary_limited: list[SampleRange] = field(default_factory=list)
    reconstructed: list[ReconstructedSpan] = field(default_factory=list)
    reconstructed_frames: int = 0
    omitted_provenance_spans: int = 0
    unresolved: tuple[SampleRange, ...] = ()
    pending: tuple[SampleRange, ...] = ()
    baseline_sectors: int = 0
    requested_sectors: int = 0

    def recovered_block(self, span: SampleRange) -> None:
        self._append_range(self.recovered, span)

    def limited_block(self, span: SampleRange) -> None:
        self._append_range(self.boundary_limited, span)

    def reconstructed_block(self, spans: tuple[ReconstructedSpan, ...]) -> None:
        self.reconstructed_frames += sum(span.source.frames for span in spans)
        remaining = MAX_RECORDED_SPANS - len(self.reconstructed)
        self.reconstructed.extend(spans[:remaining])
        self.omitted_provenance_spans += max(0, len(spans) - remaining)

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
        elif self.attempts:
            status = RecoveryStatus.CONSISTENT
        else:
            status = RecoveryStatus.NOT_RUN

        return RecoveryReport(
            status=status,
            attempts=self.attempts,
            independent_reads=self.independent_reads,
            nonfresh_reads=self.nonfresh_reads,
            read_errors=self.read_errors,
            c2_marked_frames=self.c2_marked_frames,
            shifted_reads=self.shifted_reads,
            alignment_rejections=self.alignment_rejections,
            recovered_ranges=tuple(self.recovered),
            unresolved_ranges=self.unresolved or self.pending,
            partial_overlap_reads=self.partial_overlap_reads,
            boundary_limited_ranges=tuple(self.boundary_limited),
            reconstructed_spans=tuple(self.reconstructed),
            reconstructed_frames=self.reconstructed_frames,
            omitted_provenance_spans=self.omitted_provenance_spans,
            baseline_sectors=self.baseline_sectors,
            requested_sectors=self.requested_sectors,
        )


class SecureReader:
    """Per-track reader. The device must report freshness, never just success.

    Two clean matching acquisitions are the fast path. Any disagreement, C2
    mark or failed read triggers 16-read recovery rounds with six-agreement
    strict majorities. Quality selects the finite total attempt budget.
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
    ) -> None:
        if not drive.supports_fresh_reads:
            raise DeviceError(
                DeviceErrorCode.UNSUPPORTED,
                "This drive adapter cannot establish independent audio acquisitions",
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
        self._evidence = _Evidence()
        self._anchor: Anchor | None = None
        self._end: SampleFramePosition | None = None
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

    @property
    def layout(self) -> DiscLayout:
        return self._layout

    @property
    def report(self) -> RecoveryReport:
        return self._evidence.report()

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

        if self._end != sector_position(start):
            self._anchor = None

        output = bytearray()
        position = start

        while position < start + count:
            amount = self._windows.block_size(position, start + count - position)
            pcm = self._read_block(position, amount, cancel)
            output.extend(pcm)
            self._end = sector_position(SectorAddress(position + amount))
            tail_frames = min(OVERLAP_FRAMES, len(pcm) // 4)
            self._anchor = Anchor(
                SampleFramePosition(self._end - tail_frames), pcm[-tail_frames * 4 :]
            )
            position = SectorAddress(position + amount)

        # A consensus result is not itself a fresh device acquisition.
        return ReadBlock(self.layout.media_id, start, bytes(output))

    def _read_block(
        self,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
    ) -> bytes:
        baseline = self._evidence.baseline_sectors
        requested = self._evidence.requested_sectors
        try:
            return self._recover_block(start, count, cancel)
        finally:
            if self._effort is not None:
                self._effort(
                    ReadEffort(
                        source=SampleRange(
                            sector_position(start),
                            sector_position(SectorAddress(start + count)),
                        ),
                        baseline_sectors=self._evidence.baseline_sectors - baseline,
                        requested_sectors=self._evidence.requested_sectors - requested,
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
        self._evidence.pending = (span,)
        windows = self._windows.for_block(start, count)
        self._evidence.baseline_sectors += sum(
            windows[index % len(windows)].count for index in range(2)
        )

        if (
            len({window.start for window in windows}) < 3
            or len({window.start + window.count for window in windows}) < 3
        ):
            self._evidence.limited_block(span)

        candidates: list[Candidate] = []
        observations: list[ReadBlock] = []
        seen: set[int] = set()
        recovery = False
        provenance: tuple[ReconstructedSpan, ...] = ()
        outcome = Consensus(
            None,
            (SampleRange(SampleFramePosition(0), SampleFramePosition(span.frames)),),
        )
        limit = self._settings.quality.attempts

        for attempt in range(1, limit + 1):
            cancel.check()
            self._evidence.attempts += 1
            window = windows[(attempt - 1) % len(windows)]
            self._evidence.requested_sectors += window.count
            block = self._acquire(window.start, window.count, seen, cancel)
            candidate = None

            if block is not None:
                observations.append(block)
                candidate = self._align(block, span, cancel)

            if candidate is not None:
                candidates.append(candidate)
                recovery |= (
                    candidate.shift != 0
                    or candidate.partial_overlap
                    or candidate.has_c2
                )
            else:
                recovery = True

            if len(candidates) == 2 and not recovery:
                outcome = compare_reads(candidates, span.frames, 2, cancel)
                recovery = outcome.pcm is None
            elif attempt % RECOVERY_ROUND == 0 or attempt == limit:
                repaired = reconstruct(
                    observations,
                    span,
                    self._anchor if self._settings.align_reads else None,
                    RECOVERY_AGREEMENTS,
                    cancel,
                )
                outcome = (
                    repaired.consensus
                    if repaired.ordering_required
                    else compare_reads(
                        candidates,
                        span.frames,
                        RECOVERY_AGREEMENTS,
                        cancel,
                        unplaced_reads=len(observations) - len(candidates),
                    )
                )

                if outcome.pcm is not None and repaired.ordering_required:
                    provenance = repaired.provenance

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
                        attempt=attempt,
                        limit=limit,
                        total_attempts=self._evidence.attempts,
                        unresolved_frames=sum(s.frames for s in outcome.unresolved),
                        phase=phase,
                    )
                )

            cancel.check()

            if outcome.pcm is not None:
                self._evidence.reconstructed_block(provenance)
                self._evidence.pending = ()

                if recovery:
                    self._evidence.recovered_block(span)

                return outcome.pcm

        self._evidence.unresolved = tuple(
            s.shifted(SampleFrameOffset(span.start)) for s in outcome.unresolved
        )
        raise SecureReadError(self.report)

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
            if error.code != DeviceErrorCode.READ_FAILED:
                raise

            self._evidence.read_errors += 1
            return None

        cancel.check()

        # A failed acquisition can be retried; a response for the wrong address
        # or medium violates the adapter contract and must abort immediately.
        try:
            validate_read(block, start, count, self.layout.media_id)
        except ShortReadError:
            self._evidence.read_errors += 1
            return None

        if self._settings.use_c2 and (
            block.c2_errors is None or len(block.c2_errors) != len(block.pcm) // 4
        ):
            raise DeviceError(
                DeviceErrorCode.UNSUPPORTED,
                "Source did not provide the requested C2 frame map",
            )

        if not self._settings.use_c2:
            block = replace(block, c2_errors=None)

        if (
            not block.fresh
            or block.acquisition_id is None
            or block.acquisition_id in seen
        ):
            self._evidence.nonfresh_reads += 1
            return None

        seen.add(block.acquisition_id)
        self._evidence.independent_reads += 1

        if block.c2_errors is not None:
            self._evidence.c2_marked_frames += len(
                block.c2_errors
            ) - block.c2_errors.count(0)

        return block

    def _align(
        self,
        block: ReadBlock,
        wanted: SampleRange,
        cancel: CancellationToken,
    ) -> Candidate | None:
        candidate = align_read(
            block,
            wanted,
            self._anchor if self._settings.align_reads else None,
            MAXIMUM_SHIFT,
            cancel,
        )

        if candidate is None:
            self._evidence.alignment_rejections += 1
        elif candidate.shift:
            self._evidence.shifted_reads += 1

        if candidate is not None and candidate.partial_overlap:
            self._evidence.partial_overlap_reads += 1

        return candidate
