"""Run one read pass through the shared correction and checksum pipeline."""

import time
from collections.abc import Callable
from dataclasses import replace

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.devices import (
    DeviceError,
    DeviceErrorCode,
    EdgeReadSession,
    GroupReadSession,
    ReadBlock,
    ReadRequest,
    ReadSession,
)
from openaudiocopy.core.extraction.edges import BoundaryReader
from openaudiocopy.core.extraction.recorded import RecordedReader
from openaudiocopy.core.extraction.samples import PcmBlock
from openaudiocopy.core.extraction.saved_audio import SavedReading
from openaudiocopy.core.extraction.secure.reader import SecureReader
from openaudiocopy.core.extraction.sequential import ShortReadError, validate_read
from openaudiocopy.core.extraction.stream import PcmSink, read_track_audio
from openaudiocopy.core.models.disc import DiscLayout
from openaudiocopy.core.models.measurements import ReadEffort
from openaudiocopy.core.models.operation import ReadPass
from openaudiocopy.core.models.recovery import (
    NO_RECOVERY,
    ReadMode,
    ReadObservation,
    RecoveryProgress,
    RecoveryReport,
)
from openaudiocopy.core.models.units import (
    FRAMES_PER_SECTOR,
    SampleFrameCount,
    SampleFrameOffset,
    SampleFramePosition,
    SampleRange,
    SectorAddress,
    SectorCount,
)
from openaudiocopy.core.models.verification import (
    VerificationResult,
    VerificationStatus,
)
from openaudiocopy.core.pcm.checksums import PcmChecksums, PcmDigest
from openaudiocopy.core.pcm.peak import PeakMeter
from openaudiocopy.core.planning.plan import ExtractionPlan, PlannedTrack
from openaudiocopy.core.verification.accuraterip.service import AccurateRipVerifier

from .checksums import checksum_results
from .control import TrackReadAborted, TrackSkipped
from .model import PassResult, PassStatus
from .scheduling import ReadingSchedule, RecoveryTimeLimit


class DiscardAudio:
    """Test reads still calculate checksums but never spool or encode audio."""

    def __init__(self) -> None:
        self.checksums = PcmChecksums()

    def write(self, pcm: bytes) -> int:
        self.checksums.update(pcm)
        return len(pcm)

    def digest(self) -> PcmDigest:
        return self.checksums.digest()


class MeasuredAudio:
    """Measure each track's selected source even when it feeds a shared image."""

    def __init__(self, target: PcmSink) -> None:
        self.target = target
        self.peak = PeakMeter()

    def write(self, pcm: bytes) -> int:
        written = self.target.write(pcm)
        self.peak.update(pcm)
        return written


class AcquisitionSession:
    """Keep acquisition identities scoped to the whole open drive session."""

    def __init__(
        self, source: ReadSession, schedule: ReadingSchedule | None = None
    ) -> None:
        self.source = source
        self.schedule = schedule
        self.seen: set[int] = set()
        self.force_bypass = False
        self.reads = 0
        self.nonfresh_reads = 0

    @property
    def layout(self) -> DiscLayout:
        return self.source.layout

    def read(
        self,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
        *,
        bypass_cache: bool = False,
        c2: bool = False,
    ) -> ReadBlock:
        return self._read(
            start, count, cancel, bypass_cache=bypass_cache, c2=c2, edge=False
        )

    def read_edge(
        self,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
        *,
        bypass_cache: bool = False,
        c2: bool = False,
    ) -> ReadBlock:
        return self._read(
            start, count, cancel, bypass_cache=bypass_cache, c2=c2, edge=True
        )

    @property
    def group_read_limit(self) -> int:
        return (
            self.source.group_read_limit
            if isinstance(self.source, GroupReadSession)
            else 1
        )

    def read_group(
        self,
        requests: tuple[ReadRequest, ...],
        cancel: CancellationToken,
        *,
        before_read: Callable[[int], None],
        received: Callable[[int, ReadBlock], None],
        bypass_cache: bool = False,
        c2: bool = False,
    ) -> None:
        if not isinstance(self.source, GroupReadSession):
            raise DeviceError(
                DeviceErrorCode.UNSUPPORTED, "Grouped reading is unavailable"
            )
        group_ids: set[int] = set()

        def before(index: int) -> None:
            if self.schedule is not None:
                self.schedule.before_read(cancel)
            self.reads += 1
            before_read(index)

        def accept(index: int, block: ReadBlock) -> None:
            request = requests[index]
            validate_read(block, request.start, request.count, self.layout.media_id)
            fresh = (
                block.fresh
                and block.acquisition_id is not None
                and (
                    block.acquisition_id not in self.seen
                    or block.acquisition_id in group_ids
                )
            )
            if block.acquisition_id is not None:
                if fresh:
                    group_ids.add(block.acquisition_id)
                self.seen.add(block.acquisition_id)
            self.nonfresh_reads += not fresh
            received(index, replace(block, fresh=fresh))

        try:
            self.source.read_group(
                requests,
                cancel,
                before_read=before,
                received=accept,
                bypass_cache=bypass_cache or self.force_bypass,
                c2=c2,
            )
        except (DeviceError, ShortReadError) as error:
            self._check_skip_error(error)
            raise

    def _check_skip_error(self, error: DeviceError | ShortReadError) -> None:
        if (
            self.schedule is not None
            and self.schedule.reading
            and self.schedule.policy.skip_errors
            and (
                isinstance(error, ShortReadError)
                or error.code in (DeviceErrorCode.READ_FAILED, DeviceErrorCode.TIMEOUT)
            )
        ):
            raise TrackReadAborted(f"Read or sync error: {error}") from error

    def _read(
        self,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
        *,
        bypass_cache: bool,
        c2: bool,
        edge: bool,
    ) -> ReadBlock:
        read = self.source.read
        if edge:
            if not isinstance(self.source, EdgeReadSession):
                raise DeviceError(
                    DeviceErrorCode.UNSUPPORTED, "Adapter has no edge-read command"
                )
            read = self.source.read_edge
        if self.schedule is not None:
            self.schedule.before_read(cancel)
        skip_errors = (
            self.schedule is not None
            and self.schedule.reading
            and self.schedule.policy.skip_errors
        )
        self.reads += 1
        try:
            block = read(
                start,
                count,
                cancel,
                bypass_cache=bypass_cache or self.force_bypass,
                c2=c2,
            )
            if skip_errors:
                validate_read(block, start, count, self.layout.media_id)
        except (DeviceError, ShortReadError) as error:
            self._check_skip_error(error)
            raise
        fresh = (
            block.fresh
            and block.acquisition_id is not None
            and block.acquisition_id not in self.seen
        )
        if block.acquisition_id is not None:
            self.seen.add(block.acquisition_id)
        self.nonfresh_reads += not fresh
        return replace(block, fresh=fresh)


def read_pass(
    session: AcquisitionSession,
    plan: ExtractionPlan,
    track: PlannedTrack,
    kind: ReadPass,
    target: PcmSink,
    verifier: AccurateRipVerifier,
    cancel: CancellationToken,
    progress: Callable[[SampleFrameCount], None],
    recovery_progress: Callable[[RecoveryProgress], None],
    record: Callable[[PassResult], None],
    verification_observer: Callable[[int, bytes, bool], None] | None = None,
    source_observer: Callable[[PcmBlock], None] | None = None,
    timing: Callable[[SampleRange, float], None] | None = None,
    effort: Callable[[ReadEffort], None] | None = None,
    can_reduce_speed: Callable[[], bool] | None = None,
    recovery_control: Callable[[ReadObservation, CancellationToken], bool | None]
    | None = None,
    saved: SavedReading | None = None,
    checkpoint: Callable[[PassResult, ReadEffort, float], None] | None = None,
) -> None:
    started = time.monotonic()
    schedule = session.schedule
    if schedule is None:
        schedule = ReadingSchedule(plan.settings.policy)
        session.schedule = schedule
    secure = plan.settings.read_mode == ReadMode.SECURE
    cancel = schedule.begin_pass(cancel, plan.read_range(track).frames, secure=secure)
    result = PassResult(kind=kind, status=PassStatus.READING)
    record(result)
    session.force_bypass = not secure and plan.settings.uses_cache_bypass(
        plan.drive, plan.operation
    )
    before_reads, before_nonfresh = session.reads, session.nonfresh_reads

    def observing(update: ReadObservation) -> bool | None:
        if schedule.policy.skip_errors and update.alignment_failures:
            raise TrackReadAborted("Read synchronization failed")
        if recovery_control is not None:
            return recovery_control(update, cancel)
        return None

    reader: ReadSession = session
    boundary = BoundaryReader(session, track.audio.available)

    def save_checkpoint(
        report: RecoveryReport, work: ReadEffort, seconds: float
    ) -> None:
        if checkpoint is not None:
            checkpoint(
                replace(
                    result,
                    recovery=report,
                    duration_seconds=time.monotonic() - started,
                    read_commands=max(session.reads - before_reads, report.attempts),
                    nonfresh_commands=session.nonfresh_reads - before_nonfresh,
                    edges=tuple(boundary.observations),
                ),
                work,
                seconds,
            )

    def sequential_checkpoint(
        start: SectorAddress, count: SectorCount, seconds: float, pending: bool
    ) -> None:
        if checkpoint is not None:
            checkpoint(
                replace(
                    result,
                    duration_seconds=time.monotonic() - started,
                    read_commands=session.reads - before_reads + int(pending),
                    nonfresh_commands=session.nonfresh_reads - before_nonfresh,
                    edges=tuple(boundary.observations),
                ),
                ReadEffort(
                    SampleRange(
                        SampleFramePosition(start * 588),
                        SampleFramePosition((start + count) * 588),
                    ),
                    0,
                    0,
                ),
                seconds,
            )

    try:
        if plan.settings.overread:
            boundary.prepare(
                plan.read_range(track).shifted(plan.settings.read_offset_frames),
                cancel,
                c2=secure and plan.settings.secure.use_c2,
            )
            reader = boundary
        # Optional checksum context must not change Test/Copy independence,
        # command counts or secure-recovery history for the requested audio.
        context_reader = BoundaryReader(session.source, track.audio.available)
        context_reader.available = boundary.available
        if secure:
            reader = SecureReader(
                reader,
                plan.drive,
                boundary.available,
                plan.settings.secure,
                recovery_progress,
                effort=effort,
                can_reduce_speed=can_reduce_speed,
                clock=schedule.active_read_clock,
                start_recovery=schedule.start_recovery,
                observe=observing
                if recovery_control is not None or schedule.policy.skip_errors
                else None,
                saved=saved,
                checkpoint=save_checkpoint if checkpoint is not None else None,
                block_sectors=plan.settings.read_sectors,
            )
        elif saved is not None and checkpoint is not None:
            reader = RecordedReader(reader, saved, sequential_checkpoint)
        progress(SampleFrameCount(0))
        prepared = isinstance(reader, SecureReader) and saved is not None
        prepared_frames = None
        if prepared:
            assert isinstance(reader, SecureReader)
            required = plan.read_range(track)
            requested_source = required.shifted(plan.settings.read_offset_frames)
            first = max(requested_source.start, boundary.available.start)
            last = min(requested_source.end, boundary.available.end)
            if first < last:
                source = SampleRange(
                    SampleFramePosition(first // FRAMES_PER_SECTOR * FRAMES_PER_SECTOR),
                    SampleFramePosition(
                        (last + FRAMES_PER_SECTOR - 1)
                        // FRAMES_PER_SECTOR
                        * FRAMES_PER_SECTOR
                    ),
                )

                def prepared_progress(_frames: int) -> None:
                    assert saved is not None
                    completed = sum(
                        span.frames
                        for span in saved.accepted_ranges(requested_source, cancel)
                    )
                    progress(SampleFrameCount(completed))

                def prepared_timing(span: SampleRange, seconds: float) -> None:
                    if timing is not None:
                        timing(
                            span.shifted(
                                SampleFrameOffset(-plan.settings.read_offset_frames)
                            ),
                            seconds,
                        )

                covered = reader.prepare(
                    source,
                    cancel,
                    prepared_progress,
                    prepared_timing,
                    required_source=SampleRange(first, last),
                )
                if covered != source:
                    prepared_frames = reader.prepared_frames

        measured = MeasuredAudio(target)
        pressings = (
            verifier.pressing_accumulator(track.source, track.audio.verification.frames)
            if plan.verifies_track(track)
            else None
        )
        audio = read_track_audio(
            reader,
            plan,
            track,
            measured,
            cancel,
            (lambda _frames: None) if prepared else progress,
            verifier.accumulator(track.source, track.audio.verification.frames)
            if plan.verifies_track(track)
            else None,
            verification_observer,
            source_observer,
            None if prepared else timing,
            available=boundary.available,
            read_limit=reader.delivery_limit
            if isinstance(reader, SecureReader)
            else None,
            pressings=pressings,
            context_session=context_reader,
            prepared_frames=prepared_frames,
        )
        cancel.check()
        if prepared:
            progress(SampleFrameCount(plan.read_range(track).frames))
            if prepared_frames is not None:
                assert isinstance(reader, SecureReader)
                reader.check_prepared_frames(cancel)
        if audio.output.frames != track.frames:
            raise ShortReadError(
                "Read did not deliver the planned sample count",
                expected_bytes=track.frames * 4,
                actual_bytes=audio.output.frames * 4,
            )
        result = replace(
            result,
            status=PassStatus.COMPLETE,
            digest=audio.output,
            source_peak=measured.peak.peak,
            checksums=checksum_results(plan, track, audio, kind),
            missing_ranges=audio.missing_output,
            accuraterip=(
                VerificationResult(
                    VerificationStatus.INCOMPLETE,
                    "The selected audio does not include the complete track",
                    coverage_complete=False,
                )
                if plan.settings.use_accuraterip and not plan.verifies_track(track)
                else verifier.verify(
                    track.source, audio.accuraterip, pressings=pressings, cancel=cancel
                )
            ),
            independent=secure
            or (isinstance(reader, RecordedReader) and reader.independent)
            or (
                session.reads > before_reads
                and session.nonfresh_reads == before_nonfresh
            ),
        )
    except TrackSkipped:
        result = replace(result, status=PassStatus.SKIPPED)
        raise
    except RecoveryTimeLimit as error:
        result = replace(result, status=PassStatus.FAILED)
        raise DeviceError(DeviceErrorCode.STALLED, str(error)) from error
    except JobCancelled:
        result = replace(result, status=PassStatus.CANCELLED)
        raise
    except DeviceError as error:
        if schedule.policy.skip_errors and error.code in (
            DeviceErrorCode.READ_FAILED,
            DeviceErrorCode.TIMEOUT,
            DeviceErrorCode.UNRESOLVED,
        ):
            result = replace(result, status=PassStatus.SKIPPED)
            raise TrackReadAborted(f"Read or sync error: {error}") from error
        result = replace(result, status=PassStatus.FAILED)
        raise
    except ShortReadError as error:
        if schedule.policy.skip_errors:
            result = replace(result, status=PassStatus.SKIPPED)
            raise TrackReadAborted(f"Incomplete read: {error}") from error
        result = replace(result, status=PassStatus.FAILED)
        raise
    except Exception:
        result = replace(result, status=PassStatus.FAILED)
        raise
    finally:
        schedule.finish_pass()
        result = replace(
            result,
            recovery=reader.report if isinstance(reader, SecureReader) else NO_RECOVERY,
            duration_seconds=time.monotonic() - started,
            read_commands=session.reads - before_reads,
            nonfresh_commands=session.nonfresh_reads - before_nonfresh,
            edges=tuple(boundary.observations),
        )
        record(result)
        session.force_bypass = False
