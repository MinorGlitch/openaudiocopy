"""Attach run identity and exact coverage to extraction checksum values."""

from openaudiocopy.core.extraction.stream import ExtractedAudio
from openaudiocopy.core.models.checksums import (
    ChecksumAlgorithm,
    ChecksumDefinition,
    ChecksumPurpose,
    ChecksumResult,
    PcmCoverage,
)
from openaudiocopy.core.models.operation import ReadPass
from openaudiocopy.core.planning.plan import ExtractionPlan, PlannedTrack


def checksum_results(
    plan: ExtractionPlan,
    track: PlannedTrack,
    audio: ExtractedAudio,
    kind: ReadPass = ReadPass.COPY,
) -> tuple[ChecksumResult, ...]:
    purpose = ChecksumPurpose.TEST if kind == ReadPass.TEST else ChecksumPurpose.COPY
    run_id = plan.job_id + ":test" if kind == ReadPass.TEST else plan.job_id
    output_coverage = PcmCoverage(
        plan.layout.toc_hash,
        track.audio.output.start,
        audio.output.frames,
        plan.settings.read_offset_frames,
        complete=not audio.missing_output,
    )
    results = [
        ChecksumResult(
            track.source.number,
            ChecksumDefinition(algorithm),
            purpose,
            value,
            "openaudiocopy",
            run_id,
            output_coverage,
        )
        for algorithm, value in (
            (ChecksumAlgorithm.CRC32, audio.output.crc32),
            (ChecksumAlgorithm.SHA256, audio.output.sha256),
        )
    ]

    if (ar := audio.accuraterip) is not None and ar.complete:
        coverage = PcmCoverage(
            plan.layout.toc_hash,
            track.audio.verification.start + ar.window.start,
            ar.window.frames,
            plan.settings.read_offset_frames,
            complete=True,
        )
        results.extend(
            ChecksumResult(
                track.source.number,
                ChecksumDefinition(algorithm),
                ChecksumPurpose.VERIFICATION,
                f"{value:08X}",
                "openaudiocopy",
                run_id,
                coverage,
            )
            for algorithm, value in (
                (ChecksumAlgorithm.ACCURATERIP_V1, ar.v1),
                (ChecksumAlgorithm.ACCURATERIP_V2, ar.v2),
            )
        )

    return tuple(results)
