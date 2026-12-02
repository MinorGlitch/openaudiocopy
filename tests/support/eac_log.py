"""The extraction whose log is compared with EAC's reference log."""

import hashlib
import struct
import zlib
from pathlib import Path

from openaudiocopy.core.jobs.model import (
    FilePassResult,
    JobPhase,
    JobResult,
    OutputError,
    OutputFileResult,
    PassComparison,
    PassResult,
    PassStatus,
    RunDetails,
    TrackResult,
    TrackStatus,
)
from openaudiocopy.core.models.disc import DiscLayout, DiscTrack, DriveInfo
from openaudiocopy.core.models.measurements import ExtractionMeasurements
from openaudiocopy.core.models.normalization import NormalizationGain
from openaudiocopy.core.models.operation import ExtractionOperation, ReadPass
from openaudiocopy.core.models.output import (
    AlbumMetadata,
    AudioFile,
    OutputMode,
    OutputSpan,
)
from openaudiocopy.core.models.processing import ProcessingResult
from openaudiocopy.core.models.recovery import ReadMode
from openaudiocopy.core.models.trimming import TrimResult
from openaudiocopy.core.models.units import (
    SampleFrameCount,
    SampleFramePosition,
    SampleRange,
    SectorAddress,
)
from openaudiocopy.core.models.verification import (
    VerificationMatch,
    VerificationResult,
    VerificationStatus,
)
from openaudiocopy.core.pcm.checksums import PcmDigest
from openaudiocopy.core.planning.plan import ExtractionSettings

DIRECTORY = Path("/reference")


FILENAME = "01 - Reference.wav"


PCM = struct.pack("<hh", 10000, -5000) * 44100


DIGEST = PcmDigest(
    frames=SampleFrameCount(44100),
    crc32=f"{zlib.crc32(PCM):08X}",
    sha256=hashlib.sha256(PCM).hexdigest(),
)


VERIFIED = VerificationResult(
    status=VerificationStatus.VERIFIED,
    matches=(VerificationMatch(version=2, checksum=0x12345678, confidence=9),),
    coverage_complete=True,
)


def reference_job(
    mode: OutputMode,
    operation: ExtractionOperation,
    outcome: str = "complete",
) -> JobResult:
    """Supply measured facts; no production report helper builds expectations."""
    layout = DiscLayout(
        "reference-disc",
        (DiscTrack(1, SectorAddress(0), SectorAddress(75)),),
        SectorAddress(75),
    )
    source = SampleRange(SampleFramePosition(0), SampleFramePosition(44100))
    file = AudioFile(
        filename=FILENAME,
        session_number=1,
        spans=(OutputSpan(track_number=1, source=source, file_start=source.start),),
        index_number=1 if mode == OutputMode.INDICES else None,
    )
    processing = ProcessingResult(
        source_peak=10000,
        output_peak=10000,
        normalization=NormalizationGain(),
        trim=TrimResult(input_frames=SampleFrameCount(44100)),
        retained_digest=DIGEST,
    )
    passes = []
    file_passes = []
    for kind in operation.passes:
        cancelled = outcome == "cancelled" and kind == ReadPass.COPY
        status = PassStatus.CANCELLED if cancelled else PassStatus.COMPLETE
        passes.append(
            PassResult(
                kind=kind,
                status=status,
                digest=None if cancelled else DIGEST,
                accuraterip=VerificationResult() if cancelled else VERIFIED,
                independent=True,
            )
        )
        file_passes.append(
            FilePassResult(
                file=file,
                kind=kind,
                status=status,
                digest=None if cancelled else DIGEST,
                source_digest=None if cancelled else DIGEST,
                processing=None if cancelled else processing,
                measurements=ExtractionMeasurements(
                    read_seconds=0.125 if kind == ReadPass.COPY else 0.375,
                    processing_seconds=0.125,
                    baseline_sectors=150,
                    requested_sectors=152 if kind == ReadPass.COPY else 160,
                ),
            )
        )

    # A file that cannot be written is an item error; the run completes.
    phase = {
        "complete": JobPhase.COMPLETED,
        "cancelled": JobPhase.CANCELLED,
        "output_failure": JobPhase.COMPLETED,
    }[outcome]
    published = outcome == "complete" and operation.writes_audio
    if published:
        track_status = TrackStatus.WRITTEN
    elif outcome == "complete":
        track_status = TrackStatus.TESTED
    else:
        track_status = (
            TrackStatus.CANCELLED if outcome == "cancelled" else TrackStatus.FAILED
        )
    comparison = PassComparison.NOT_RUN
    if operation == ExtractionOperation.TEST_COPY:
        comparison = (
            PassComparison.INCOMPLETE
            if outcome == "cancelled"
            else PassComparison.MATCH
        )
    outputs = ()
    if published:
        outputs = (
            OutputFileResult(
                path=DIRECTORY / FILENAME,
                digest=DIGEST,
                track_numbers=(1,),
                source_filename=FILENAME,
                processing=processing,
            ),
        )

    return JobResult(
        job_id="reference-job",
        phase=phase,
        virtual_source=True,
        tracks=(
            TrackResult(
                number=1,
                title="Reference",
                status=track_status,
                output=DIRECTORY / FILENAME if published else None,
                output_checked=published,
                file_range=source,
                passes=tuple(passes),
                comparison=comparison,
            ),
        ),
        directory=DIRECTORY,
        output_errors=(
            (OutputError(DIRECTORY / FILENAME, "Output publication failed"),)
            if outcome == "output_failure"
            else ()
        ),
        outputs=outputs,
        operation=operation,
        file_passes=tuple(file_passes),
        details=RunDetails(
            version="0.1.0",
            started_at="2026-10-28T10:00:00+00:00",
            finished_at="2026-10-28T10:00:01+00:00",
            drive=DriveInfo("reference-drive", "Reference Drive", virtual=True),
            layout=layout,
            settings=ExtractionSettings(read_mode=ReadMode.SECURE),
            album=AlbumMetadata(title="Reference Album", performer="Reference Artist"),
            output_mode=mode,
            report_checksum=False,
            private_report_paths=False,
        ),
    )
