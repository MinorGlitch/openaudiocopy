"""Collect candidate audio separately; it cannot satisfy a secure read."""

import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace
from functools import partial
from pathlib import Path

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import (
    AudioDrive,
    DeviceError,
    DeviceErrorCode,
    ReadBlock,
)
from openaudiocopy.core.extraction.conflicts import ReadConflicts
from openaudiocopy.core.extraction.drive_control import DriveControl
from openaudiocopy.core.extraction.edges import BoundaryReader
from openaudiocopy.core.extraction.samples import PcmBlock, read_samples
from openaudiocopy.core.extraction.saved_audio import SavedReadStatus
from openaudiocopy.core.extraction.secure.reader import PreviousReadError, SecureReader
from openaudiocopy.core.extraction.tray import ExtractionTray
from openaudiocopy.core.jobs.measurements import FileMeasurements
from openaudiocopy.core.jobs.model import JobResult
from openaudiocopy.core.jobs.reading import AcquisitionSession
from openaudiocopy.core.models.audio import MissingSamples
from openaudiocopy.core.models.database_recovery import CollectedRead
from openaudiocopy.core.models.measurements import ReadEffort
from openaudiocopy.core.models.operation import ReadPass
from openaudiocopy.core.models.recovery import RecoveryReport
from openaudiocopy.core.models.units import (
    SampleFrameOffset,
    SampleFramePosition,
    SampleRange,
    SectorAddress,
    SectorCount,
)
from openaudiocopy.core.planning.plan import ExtractionPlan
from openaudiocopy.core.repair.model import RepairAudio
from openaudiocopy.outputs.repair_audio import RepairCapture
from openaudiocopy.outputs.repair_audio import blocks as repair_blocks
from openaudiocopy.outputs.saved_audio import SavedAudioStore, SavedTrackAudio

from .portions import CandidatePortions, candidate_portions


@dataclass(frozen=True, slots=True)
class CandidateAudio:
    source: RepairAudio
    uncertain: tuple[SampleRange, ...]
    erasures: tuple[SampleRange, ...]
    warnings: tuple[str, ...]
    reads: tuple[CollectedRead, ...]


class CandidateReader:
    def __init__(
        self,
        reader: SecureReader,
        saved: SavedTrackAudio,
        *,
        align: bool,
        checkpoint_conflicts: Callable[[], None] | None = None,
        conflicts: ReadConflicts | None = None,
        ordering_conflicts: ReadConflicts | None = None,
    ) -> None:
        self.reader, self.saved = reader, saved
        self.uncertain: list[SampleRange] = []
        self.conflicts = conflicts if conflicts is not None else ReadConflicts()
        self.ordering_conflicts = (
            ordering_conflicts if ordering_conflicts is not None else ReadConflicts()
        )
        self._checkpoint_conflicts = checkpoint_conflicts
        self.layout = reader.layout
        self.align = align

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
            raise ValueError("Candidate collection uses the configured secure reader")
        end = (start + count) * 588
        cursor = start * 588
        self.reader.check_saved_audio(
            SampleRange(SampleFramePosition(cursor), SampleFramePosition(end)), cancel
        )
        chunks = []
        while cursor < end:
            cancel.check()
            saved = self.saved.store.snapshot()
            blocks = [
                item
                for item in saved.blocks
                if item.kind == self.saved.kind
                and item.track == self.saved.track
                and item.source.start <= cursor < item.source.end
            ]
            blocks.sort(key=lambda item: item.status != SavedReadStatus.ACCEPTED)
            if blocks:
                block = blocks[0]
                stop = min(end, block.source.end)
                wanted = SampleRange(
                    SampleFramePosition(cursor), SampleFramePosition(stop)
                )
                if self.saved.pending_checks(wanted):
                    # A restored subdivision may have published new child
                    # checks. Finish them and select coverage again, since they
                    # can withdraw the record currently under the cursor.
                    self.reader.check_saved_audio(wanted, cancel)
                    continue
                pcm = self.saved.read_portion(
                    wanted, cancel, candidates=block.status != SavedReadStatus.ACCEPTED
                )
                if pcm is None:
                    raise ValueError("Saved candidate audio is incomplete")
                if block.status == SavedReadStatus.ACCEPTED:
                    self._reuse_overlap(wanted.end, cancel)
                if block.status == SavedReadStatus.CANDIDATE:
                    portions = candidate_portions(
                        self.saved,
                        block,
                        wanted,
                        pcm,
                        cancel,
                        media_id=self.layout.media_id,
                        align=self.align,
                        record_conflicts=self._record_conflicts,
                        record_ordering_conflicts=self._record_ordering_conflicts,
                    )
                    pcm = portions.pcm
                    self.uncertain.extend(portions.uncertain)
                chunks.append(pcm)
                cursor = stop
                continue
            try:
                first_sector = SectorAddress(cursor // 588)
                block = self.reader.read(
                    first_sector, SectorCount(end // 588 - first_sector), cancel
                )
            except DeviceError as error:
                # Earlier chunks may already have reached the repair capture.
                # Invalidation must discard that capture, not turn stale bytes
                # into an ordinary candidate for a different current range.
                if isinstance(error, PreviousReadError):
                    raise
                if error.code != DeviceErrorCode.UNRESOLVED:
                    raise
                latest = self.saved.store.snapshot()
                if not any(
                    item.kind == self.saved.kind
                    and item.track == self.saved.track
                    and item.source.start <= cursor < item.source.end
                    for item in latest.blocks
                ):
                    # No independently acquired, aligned observation exists here.
                    raise
            else:
                chunks.append(block.pcm[(cursor - first_sector * 588) * 4 :])
                cursor = end
        return ReadBlock(self.layout.media_id, start, b"".join(chunks))

    def _record_conflicts(self, intervals: tuple[SampleRange, ...]) -> None:
        self.conflicts.include(intervals)
        if self._checkpoint_conflicts is not None:
            self._checkpoint_conflicts()

    def _record_ordering_conflicts(self, intervals: tuple[SampleRange, ...]) -> None:
        self.ordering_conflicts.include(intervals)
        if self._checkpoint_conflicts is not None:
            self._checkpoint_conflicts()

    def _reuse_overlap(
        self, end: SampleFramePosition, cancel: CancellationToken
    ) -> None:
        # Candidate collection can mix saved portions with later drive reads.
        # Consume the last complete accepted sector through the ordinary reader
        # so later overlap checks retain its original acquisition history.
        start = SectorAddress(end // 588 - 1)
        if self.saved.accepted(start, SectorCount(1), cancel) is not None:
            self.reader.read(start, SectorCount(1), cancel)


def collect_candidates(
    plan: ExtractionPlan,
    previous: JobResult,
    drive: AudioDrive,
    store: SavedAudioStore,
    directory: Path,
    cancel: CancellationToken,
    progress: Callable[[str], None],
    record: Callable[[CollectedRead], None],
    *,
    checkpoints: bool = False,
) -> CandidateAudio:
    if drive.info != plan.drive:
        raise ValueError("Drive configuration changed since extraction")
    intervals = tuple(plan.read_range(track) for track in plan.tracks)
    extent = SampleRange(
        min(interval.start for interval in intervals),
        max(interval.end for interval in intervals),
    )
    capture = RepairCapture(directory, extent, folder="candidate")
    uncertain: list[SampleRange] = []
    erasures: list[SampleRange] = []
    warnings: list[str] = []
    reads: list[CollectedRead] = []
    try:
        with drive.open(plan.layout.media_id, cancel=cancel) as native:
            if native.layout != plan.layout:
                raise DeviceError(
                    DeviceErrorCode.MEDIA_CHANGED, "The CD layout changed"
                )
            tray = ExtractionTray(native, warnings.append)
            control = DriveControl(native, plan.settings.speed, warnings.append)
            session = AcquisitionSession(native)
            try:
                if plan.settings.lock_tray:
                    tray.lock(cancel)
                control.prepare(cancel)
                if plan.settings.speed.spin_up:
                    track = plan.tracks[0]
                    available = track.audio.available
                    desired = (
                        plan.read_range(track).start + plan.settings.read_offset_frames
                    ) // 588
                    end = available.end // 588
                    first = max(available.start // 588, min(desired, end - 1))
                    control.warm_up(
                        session,
                        SectorAddress(first),
                        SectorCount(min(16, plan.drive.max_read_sectors, end - first)),
                        cancel,
                        end=SectorAddress(end),
                    )
                for track in plan.tracks:
                    cancel.check()
                    progress(
                        f"Collecting recovery audio: track {track.source.number:02d}"
                    )
                    boundary = BoundaryReader(session, track.audio.available)
                    if plan.settings.overread:
                        boundary.prepare(
                            plan.read_range(track).shifted(
                                plan.settings.read_offset_frames
                            ),
                            cancel,
                            c2=plan.settings.secure.use_c2,
                        )
                    saved = store.reading(ReadPass.COPY, track.source.number)
                    measures = FileMeasurements(
                        plan.output.files, plan.settings.read_offset_frames
                    )
                    number = track.source.number

                    started = time.monotonic()
                    before, nonfresh = session.reads, session.nonfresh_reads
                    candidate_conflicts = _previous_conflicts(previous, number)
                    candidate_ordering = _previous_conflicts(
                        previous, number, ordering=True
                    )
                    checkpoint = _collection_checkpoint(
                        session,
                        number,
                        measures,
                        record,
                        started,
                        before,
                        nonfresh,
                        candidate_conflicts,
                        candidate_ordering,
                    )

                    secure = SecureReader(
                        boundary if plan.settings.overread else session,
                        plan.drive,
                        boundary.available,
                        plan.settings.secure,
                        saved=saved,
                        effort=partial(measures.effort, number),
                        observe=lambda update: control.observe(update, cancel),
                        checkpoint=checkpoint if checkpoints else None,
                    )
                    reader = CandidateReader(
                        secure,
                        saved,
                        align=plan.settings.secure.align_reads,
                        conflicts=candidate_conflicts,
                        ordering_conflicts=candidate_ordering,
                        checkpoint_conflicts=partial(
                            _checkpoint_conflicts,
                            reader=secure,
                            checkpoint=checkpoint,
                            source=plan.read_range(track).shifted(
                                plan.settings.read_offset_frames
                            ),
                            started=started,
                        ),
                    )
                    try:
                        for block in read_samples(
                            reader,
                            plan.read_range(track),
                            boundary.available,
                            plan.layout.media_id,
                            SectorCount(
                                min(
                                    plan.settings.read_sectors,
                                    plan.drive.max_read_sectors,
                                )
                            ),
                            cancel,
                            correction=plan.settings.read_offset_frames,
                            missing=MissingSamples.PAD_SILENCE,
                        ):
                            if (
                                not block.observed
                                and plan.settings.missing_samples
                                == MissingSamples.ERROR
                                and block.within(track.audio.output) is not None
                            ):
                                raise ValueError(
                                    "Output needs unavailable boundary samples"
                                )
                            capture.write(block)
                    finally:
                        elapsed = time.monotonic() - started
                        measures.reading(number, plan.read_range(track), elapsed)
                        measured = CollectedRead(
                            track=number,
                            recovery=candidate_ordering.add_to(
                                candidate_conflicts.add_to(secure.report), ordering=True
                            ),
                            duration_seconds=elapsed,
                            read_commands=session.reads - before,
                            nonfresh_commands=session.nonfresh_reads - nonfresh,
                            files=tuple(
                                (file.filename, measures.result(file.filename))
                                for file in plan.output.files
                            ),
                        )
                        reads.append(measured)
                        record(measured)
                        if checkpoints and store.changed is not None:
                            store.changed()
                    correction = SampleFrameOffset(-plan.settings.read_offset_frames)
                    requested = plan.read_range(track)
                    for raw in (
                        *reader.uncertain,
                        *measured.recovery.conflicting_read_ranges,
                        *measured.recovery.conflicting_order_ranges,
                    ):
                        corrected = raw.shifted(correction)
                        first, last = (
                            max(corrected.start, requested.start),
                            min(corrected.end, requested.end),
                        )
                        if first < last:
                            uncertain.append(SampleRange(first, last))
                    for raw in measured.recovery.conflicting_read_ranges:
                        corrected = raw.shifted(correction)
                        first = max(corrected.start, requested.start)
                        last = min(corrected.end, requested.end)
                        if first < last:
                            erasures.append(SampleRange(first, last))
            finally:
                control.restore()
                tray.release()
        # Unselected gaps in a sparse request are explicitly missing, and must
        # never be mistaken for measured audio by a checksum or output route.
        cursor = extent.start
        for interval in (*capture.ranges, SampleRange(extent.end, extent.end)):
            while cursor < interval.start:
                count = min(65536, interval.start - cursor)
                capture.write(PcmBlock(cursor, bytes(count * 4), observed=False))
                cursor = SampleFramePosition(cursor + count)
            cursor = interval.end
        audio = capture.finish(cancel)
        if audio is None:
            raise ValueError("Candidate reads disagree in overlapping audio")
        return CandidateAudio(
            source=audio,
            uncertain=tuple(uncertain),
            erasures=tuple(erasures),
            warnings=tuple(warnings),
            reads=tuple(reads),
        )
    except BaseException:
        capture.discard()
        raise


def refine_candidates(
    plan: ExtractionPlan,
    candidate: CandidateAudio,
    store: SavedAudioStore,
    directory: Path,
    cancel: CancellationToken,
    progress: Callable[[str], None],
    record: Callable[[CollectedRead], None],
) -> CandidateAudio:
    """Make one unverified alternative from retained originals, without drive I/O."""
    readings = {reading.track: reading for reading in candidate.reads}
    if any(track.source.number not in readings for track in plan.tracks):
        raise ValueError(
            "Candidate refinement requires its original collection reports"
        )
    uncertain = list(candidate.uncertain)
    erasures = list(candidate.erasures)
    correction = SampleFrameOffset(plan.settings.read_offset_frames)
    requested = {track.source.number: plan.read_range(track) for track in plan.tracks}
    conflicts = {}
    ordering = {}
    for number, reading in readings.items():
        values, orders = ReadConflicts(), ReadConflicts()
        values.include(reading.recovery.conflicting_read_ranges)
        values.compacted |= reading.recovery.conflicting_ranges_compacted
        orders.include(reading.recovery.conflicting_order_ranges)
        orders.compacted |= reading.recovery.conflicting_order_ranges_compacted
        conflicts[number], ordering[number] = values, orders

    def corrected_ranges(
        number: int, ranges: tuple[SampleRange, ...]
    ) -> tuple[SampleRange, ...]:
        wanted = requested[number]
        intervals = []
        for raw in ranges:
            corrected = raw.shifted(SampleFrameOffset(-correction))
            first = max(corrected.start, wanted.start, candidate.source.extent.start)
            last = min(corrected.end, wanted.end, candidate.source.extent.end)
            if first < last:
                intervals.append(SampleRange(first, last))
        return tuple(intervals)

    def evidence(
        number: int, ranges: tuple[SampleRange, ...], *, is_ordering: bool
    ) -> None:
        history = ordering[number] if is_ordering else conflicts[number]
        history.include(ranges)
        for interval in corrected_ranges(number, ranges):
            if interval not in uncertain:
                uncertain.append(interval)
            if not is_ordering and interval not in erasures:
                erasures.append(interval)
        old = readings[number]
        report = ordering[number].add_to(
            conflicts[number].add_to(old.recovery), ordering=True
        )
        if report != old.recovery:
            readings[number] = replace(old, recovery=report)
            record(readings[number])

    capture = RepairCapture(directory, candidate.source.extent, folder="candidate")
    try:
        progress("Refining recovery audio from saved reads")
        for block in repair_blocks(candidate.source, cancel):
            cancel.check()
            output = bytearray(block.pcm)
            applied: list[PcmBlock] = []
            if block.observed:
                for track in plan.tracks:
                    number = track.source.number
                    portion = block.within(requested[number])
                    if portion is None:
                        continue
                    for changed, refined in _refine_saved_portion(
                        store.reading(ReadPass.COPY, number),
                        portion,
                        cancel,
                        media_id=plan.layout.media_id,
                        correction=correction,
                        align=plan.settings.secure.align_reads,
                        record_conflicts=partial(evidence, number, is_ordering=False),
                        record_ordering_conflicts=partial(
                            evidence, number, is_ordering=True
                        ),
                    ):
                        for interval in corrected_ranges(number, refined.uncertain):
                            if interval not in uncertain:
                                uncertain.append(interval)
                        _overlay_refinement(block, output, changed, applied)
            capture.write(replace(block, pcm=bytes(output)))
        audio = capture.finish(cancel)
        if audio is None:
            raise ValueError("Refined candidate audio is incomplete")
        return CandidateAudio(
            source=audio,
            uncertain=tuple(uncertain),
            erasures=tuple(erasures),
            warnings=candidate.warnings,
            reads=tuple(readings[reading.track] for reading in candidate.reads),
        )
    except BaseException:
        capture.discard()
        raise


def _refine_saved_portion(
    saved: SavedTrackAudio,
    portion: PcmBlock,
    cancel: CancellationToken,
    *,
    media_id: str,
    correction: SampleFrameOffset,
    align: bool,
    record_conflicts: Callable[[tuple[SampleRange, ...]], None],
    record_ordering_conflicts: Callable[[tuple[SampleRange, ...]], None],
) -> Iterator[tuple[PcmBlock, CandidatePortions]]:
    """Visit retained candidate intervals without treating gaps as observations."""
    cursor = portion.start + correction
    raw_end = cursor + portion.frames
    while cursor < raw_end:
        cancel.check()
        records = tuple(
            item
            for item in saved.store.snapshot().blocks
            if item.kind == saved.kind
            and item.track == saved.track
            and item.status == SavedReadStatus.CANDIDATE
            and item.source.start < raw_end
            and cursor < item.source.end
        )
        available = next(
            (item for item in records if item.source.start <= cursor), None
        )
        if available is None:
            cursor = min((item.source.start for item in records), default=raw_end)
            continue
        stop = min(raw_end, available.source.end)
        wanted = SampleRange(SampleFramePosition(cursor), SampleFramePosition(stop))
        first = cursor - correction - portion.start
        data = portion.pcm[first * 4 : (first + wanted.frames) * 4]
        refined = candidate_portions(
            saved,
            available,
            wanted,
            data,
            cancel,
            media_id=media_id,
            align=align,
            record_conflicts=record_conflicts,
            record_ordering_conflicts=record_ordering_conflicts,
            prepare_candidate=True,
        )
        yield (
            PcmBlock(SampleFramePosition(cursor - correction), refined.pcm, True),
            refined,
        )
        cursor = stop


def _overlay_refinement(
    block: PcmBlock, output: bytearray, changed: PcmBlock, applied: list[PcmBlock]
) -> None:
    for prior in applied:
        overlap = changed.within(
            SampleRange(prior.start, SampleFramePosition(prior.start + prior.frames))
        )
        if overlap is None:
            continue
        relative = overlap.start - prior.start
        if overlap.pcm != prior.pcm[relative * 4 : (relative + overlap.frames) * 4]:
            raise ValueError("Saved refinements disagree in overlapping audio")
    applied.append(changed)
    first = changed.start - block.start
    output[first * 4 : (first + changed.frames) * 4] = changed.pcm


def _previous_conflicts(
    previous: JobResult, number: int, *, ordering: bool = False
) -> ReadConflicts:
    """Retain disputed Copy audio across failed database attempts and restarts."""
    conflicts = ReadConflicts()
    track = next((item for item in previous.tracks if item.number == number), None)
    copy = track.pass_result(ReadPass.COPY) if track is not None else None
    reports = []
    if copy is not None:
        reports.append(copy.recovery)
    for attempt in previous.database_recovery:
        for reading in attempt.reads:
            if reading.track == number:
                reports.append(reading.recovery)
    for report in reports:
        if ordering:
            conflicts.include(report.conflicting_order_ranges)
            conflicts.compacted |= report.conflicting_order_ranges_compacted
        else:
            conflicts.include(report.conflicting_read_ranges)
            conflicts.compacted |= report.conflicting_ranges_compacted
    return conflicts


def _collection_checkpoint(
    session: AcquisitionSession,
    number: int,
    measures: FileMeasurements,
    record: Callable[[CollectedRead], None],
    started: float,
    before: int,
    nonfresh: int,
    conflicts: ReadConflicts,
    ordering_conflicts: ReadConflicts,
) -> Callable[[RecoveryReport, ReadEffort, float], None]:
    def checkpoint(report: RecoveryReport, work: ReadEffort, seconds: float) -> None:
        pending = measures.pending(number, work, seconds)
        record(
            CollectedRead(
                track=number,
                recovery=ordering_conflicts.add_to(
                    conflicts.add_to(report), ordering=True
                ),
                duration_seconds=time.monotonic() - started,
                read_commands=max(session.reads - before, report.attempts),
                nonfresh_commands=session.nonfresh_reads - nonfresh,
                files=tuple(pending.items()),
            )
        )

    return checkpoint


def _checkpoint_conflicts(
    *,
    reader: SecureReader,
    checkpoint: Callable[[RecoveryReport, ReadEffort, float], None],
    source: SampleRange,
    started: float,
) -> None:
    # Subsequent secure-reader checkpoints must retain evidence from candidate
    # reconstruction too, including before the collector's final report exists.
    checkpoint(
        reader.report,
        ReadEffort(source=source, baseline_sectors=0, requested_sectors=0),
        time.monotonic() - started,
    )
