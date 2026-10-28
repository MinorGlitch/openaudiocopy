"""Run one read pass through the shared correction and checksum pipeline."""

import time
from collections.abc import Callable
from dataclasses import replace

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.devices import ReadBlock, ReadSession
from openaudiocopy.core.extraction.samples import PcmBlock
from openaudiocopy.core.extraction.secure.reader import SecureReader
from openaudiocopy.core.extraction.sequential import ShortReadError
from openaudiocopy.core.extraction.stream import PcmSink, read_track_audio
from openaudiocopy.core.models.disc import DiscLayout
from openaudiocopy.core.models.measurements import ReadEffort
from openaudiocopy.core.models.operation import ReadPass
from openaudiocopy.core.models.recovery import NO_RECOVERY, ReadMode, RecoveryProgress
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
from .control import TrackSkipped
from .model import PassResult, PassStatus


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

    def __init__(self, source: ReadSession) -> None:
        self.source = source
        self.seen: set[int] = set()
        self.force_bypass = False
        self.reads = 0
        self.unproven = 0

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
        self.reads += 1
        block = self.source.read(
            start,
            count,
            cancel,
            bypass_cache=bypass_cache or self.force_bypass,
            c2=c2,
        )
        fresh = (
            block.fresh
            and block.acquisition_id is not None
            and block.acquisition_id not in self.seen
        )
        if block.acquisition_id is not None:
            self.seen.add(block.acquisition_id)
        self.unproven += not fresh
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
    canonical_observer: Callable[[int, bytes, bool], None] | None = None,
    source_observer: Callable[[PcmBlock], None] | None = None,
    timing: Callable[[SampleRange, float], None] | None = None,
    effort: Callable[[ReadEffort], None] | None = None,
) -> None:
    started = time.monotonic()
    result = PassResult(kind=kind, status=PassStatus.READING)
    record(result)
    secure = plan.settings.read_mode == ReadMode.SECURE
    session.force_bypass = not secure and plan.settings.uses_cache_bypass(
        plan.drive, plan.operation
    )
    before_reads, before_unproven = session.reads, session.unproven
    reader: ReadSession = session
    try:
        if secure:
            reader = SecureReader(
                session,
                plan.drive,
                track.audio.available,
                plan.settings.secure,
                recovery_progress,
                effort=effort,
            )
        progress(SampleFrameCount(0))
        measured = MeasuredAudio(target)
        audio = read_track_audio(
            reader,
            plan,
            track,
            measured,
            cancel,
            progress,
            verifier.accumulator(track.source, track.audio.canonical.frames)
            if plan.verifies_track(track)
            else None,
            canonical_observer,
            source_observer,
            timing,
        )
        cancel.check()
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
                else verifier.verify(track.source, audio.accuraterip)
            ),
            independent=secure
            or (session.reads > before_reads and session.unproven == before_unproven),
        )
    except TrackSkipped:
        result = replace(result, status=PassStatus.SKIPPED)
        raise
    except JobCancelled:
        result = replace(result, status=PassStatus.CANCELLED)
        raise
    except Exception:
        result = replace(result, status=PassStatus.FAILED)
        raise
    finally:
        result = replace(
            result,
            recovery=reader.report if isinstance(reader, SecureReader) else NO_RECOVERY,
            duration_seconds=time.monotonic() - started,
            read_commands=session.reads - before_reads,
            unproven_commands=session.unproven - before_unproven,
        )
        record(result)
        session.force_bypass = False
