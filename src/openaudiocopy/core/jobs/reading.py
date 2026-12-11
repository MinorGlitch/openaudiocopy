"""Run one read pass through the shared correction and checksum pipeline."""

import time
from collections import deque
from collections.abc import Callable
from dataclasses import replace

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.devices import (
    DeviceError,
    DeviceErrorCode,
    EdgeReadSession,
    ReadBlock,
    ReadSession,
)
from openaudiocopy.core.extraction.block_digests import BlockDigests
from openaudiocopy.core.extraction.edges import BoundaryReader
from openaudiocopy.core.extraction.samples import PcmBlock
from openaudiocopy.core.extraction.secure.reader import (
    DeliveredTail,
    SecureReader,
    TakenPosition,
)
from openaudiocopy.core.extraction.sequential import (
    ReadPositionError,
    ShortReadError,
    validate_read,
)
from openaudiocopy.core.extraction.stream import PcmSink, read_track_audio
from openaudiocopy.core.extraction.synchronized import SynchronizedReader
from openaudiocopy.core.models.disc import DiscLayout
from openaudiocopy.core.models.measurements import ReadEffort
from openaudiocopy.core.models.operation import ReadPass
from openaudiocopy.core.models.recovery import (
    NO_RECOVERY,
    ReadMode,
    ReadObservation,
    RecoveryProgress,
)
from openaudiocopy.core.models.units import (
    SampleFrameCount,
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
from .model import LengthError, PassResult, PassStatus
from .scheduling import ReadingSchedule

# Passes whose last delivered audio a later pass can go on from. In Test &
# Copy the pass before a track's copy is its test, which ended elsewhere; the
# one before that ended where the track begins.
REMEMBERED_PASSES = 2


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

    def skip(self, frames: int) -> None:
        self.target.skip(frames)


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
        # What the secure readers of the latest passes delivered last. On a
        # drive without accurate stream the next pass is aligned to it.
        self.delivered_tails: deque[DeliveredTail] = deque(maxlen=REMEMBERED_PASSES)
        # Positions the secure readers took from trial reads, by the first
        # sector the trials read. A later pass over the same audio uses them
        # again, so that Test and Copy deliver the same samples.
        self.taken_positions: dict[SectorAddress, TakenPosition] = {}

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
    speed_control: Callable[[ReadObservation, CancellationToken], bool] | None = None,
    block_digests: BlockDigests | None = None,
) -> None:
    started = time.monotonic()
    schedule = session.schedule
    if schedule is None:
        schedule = ReadingSchedule(plan.settings.policy)
        session.schedule = schedule
    secure = plan.settings.read_mode.secure
    cancel = schedule.begin_pass(cancel, plan.read_range(track).frames)
    result = PassResult(kind=kind, status=PassStatus.READING)
    record(result)
    session.force_bypass = not secure and plan.settings.uses_cache_bypass(
        plan.drive, plan.operation
    )
    before_reads, before_nonfresh = session.reads, session.nonfresh_reads

    def observing(update: ReadObservation) -> bool:
        """Act on the reader's observation; return whether the speed changed."""
        # With skip_errors, a failed command has already ended the track, so
        # a sweep reported for its failed commands never gets here.
        if schedule.policy.skip_errors and update.settled and update.open_frames:
            raise TrackReadAborted("Read or sync error: suspicious audio")
        if speed_control is None:
            return False
        return speed_control(update, cancel)

    reader: ReadSession = session
    boundary = BoundaryReader(session, track.audio.available)
    # Synchronize between tracks: a reader goes on from the audio delivered
    # last where it ends at the sector the track begins.
    earlier = (
        tuple(session.delivered_tails) if plan.settings.sync_track_junctions else ()
    )

    try:
        if plan.settings.overread:
            boundary.prepare(
                plan.read_range(track).shifted(plan.settings.read_offset_frames),
                cancel,
                c2=secure and plan.settings.secure.use_c2,
            )
            reader = boundary
        # Optional checksum context must not change Test/Copy independence or
        # command counts for the requested audio.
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
                observe=observing,
                block_sectors=plan.settings.read_sectors,
                planned=plan.read_range(track).shifted(
                    plan.settings.read_offset_frames
                ),
                earlier=earlier,
                earlier_positions=tuple(session.taken_positions.values()),
            )
        elif plan.settings.read_mode == ReadMode.FAST:
            reader = SynchronizedReader(
                reader, plan.drive, boundary.available, earlier=earlier
            )
        progress(SampleFrameCount(0))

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
            progress,
            verifier.accumulator(track.source, track.audio.verification.frames)
            if plan.verifies_track(track)
            else None,
            verification_observer,
            source_observer,
            timing,
            available=boundary.available,
            read_limit=reader.delivery_limit
            if isinstance(reader, SecureReader)
            else None,
            pressings=pressings,
            context_session=context_reader,
            # Burst reads are not aligned, so neither is their context.
            align_context=(secure and plan.settings.secure.align_reads)
            or plan.settings.read_mode == ReadMode.FAST,
            block_digests=block_digests,
        )
        cancel.check()
        # Omitted samples shorten the expected file, as in EAC.
        expected = track.frames - sum(r.frames for r in audio.omitted_output)
        if audio.output.frames != expected:
            raise ShortReadError(
                "Read did not deliver the planned sample count",
                expected_bytes=expected * 4,
                actual_bytes=audio.output.frames * 4,
            )
        result = replace(
            result,
            status=PassStatus.COMPLETE,
            digest=audio.output,
            source_peak=measured.peak.peak,
            checksums=checksum_results(plan, track, audio, kind),
            missing_ranges=audio.missing_output,
            omitted_ranges=audio.omitted_output,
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
            or (
                session.reads > before_reads
                and session.nonfresh_reads == before_nonfresh
            ),
        )
    except TrackSkipped:
        result = replace(result, status=PassStatus.SKIPPED)
        raise
    except JobCancelled:
        result = replace(result, status=PassStatus.CANCELLED)
        raise
    except DeviceError as error:
        if schedule.policy.skip_errors and error.code in (
            DeviceErrorCode.READ_FAILED,
            DeviceErrorCode.TIMEOUT,
        ):
            result = replace(result, status=PassStatus.SKIPPED)
            raise TrackReadAborted(f"Read or sync error: {error}") from error
        result = replace(result, status=PassStatus.FAILED)
        if isinstance(error, ReadPositionError):
            result = replace(result, position_failures=(error.source,))
        raise
    except ShortReadError as error:
        if schedule.policy.skip_errors:
            result = replace(result, status=PassStatus.SKIPPED)
            raise TrackReadAborted(f"Incomplete read: {error}") from error
        result = replace(
            result,
            status=PassStatus.FAILED,
            length_error=LengthError.TOO_MANY_SAMPLES
            if error.excess
            else LengthError.MISSING_SAMPLES,
        )
        raise
    except Exception:
        result = replace(result, status=PassStatus.FAILED)
        raise
    finally:
        schedule.finish_pass()
        tail = (
            reader.delivered_tail
            if isinstance(reader, SecureReader | SynchronizedReader)
            else None
        )
        if tail is not None:
            session.delivered_tails.append(tail)
        if isinstance(reader, SecureReader):
            for position in reader.taken_positions:
                session.taken_positions[position.first] = position
        result = replace(
            result,
            recovery=reader.report
            if isinstance(reader, SecureReader | SynchronizedReader)
            else NO_RECOVERY,
            duration_seconds=time.monotonic() - started,
            read_commands=session.reads - before_reads,
            nonfresh_commands=session.nonfresh_reads - before_nonfresh,
            edges=tuple(boundary.observations),
        )
        record(result)
        session.force_bypass = False
