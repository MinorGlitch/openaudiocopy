"""Extraction failures remain separate from padding and external verification."""

from openaudiocopy.core.jobs.model import (
    JobPhase,
    JobResult,
    PassComparison,
    PassStatus,
)
from openaudiocopy.core.models.operation import ReadPass


def has_errors(job: JobResult) -> bool:
    if job.failure is not None or job.phase in (JobPhase.FAILED, JobPhase.CANCELLED):
        return True
    if any(p.status != PassStatus.COMPLETE for p in job.file_passes):
        return True

    test_files = {
        p.file.filename: p for p in job.file_passes if p.kind == ReadPass.TEST
    }
    for copy in job.file_passes:
        test = test_files.get(copy.file.filename)
        if (
            copy.kind == ReadPass.COPY
            and test is not None
            and (test.digest != copy.digest or test.source_digest != copy.source_digest)
        ):
            return True

    for track in job.tracks:
        if any(p.status != PassStatus.COMPLETE for p in track.passes):
            return True
        if any(p.recovery.suspicious_ranges for p in track.passes):
            return True
        if track.comparison == PassComparison.MISMATCH:
            return True

        test, copy = track.pass_result(ReadPass.TEST), track.pass_result(ReadPass.COPY)
        # Padding can make the coverage comparison incomplete, but must not
        # conceal an actual disagreement between the delivered streams.
        if (
            test is not None
            and copy is not None
            and (
                test.digest is None or copy.digest is None or test.digest != copy.digest
            )
        ):
            return True
        if track.comparison == PassComparison.INCOMPLETE and not any(
            p.missing_ranges for p in track.passes
        ):
            return True

    return False


def failure_label(code: str) -> str:
    return {
        "short_read": "Missing samples",
        "too_many_samples": "Too many samples",
        "timing_problem": "Timing problem",
        "read_failed": "Read error",
        "output_io": "File write error",
        "output_integrity": "Output validation failed",
        "encoding_failed": "Encoder error",
        "encoder_unavailable": "Encoder unavailable",
        "log_failed": "Log file write error",
    }.get(code, "Extraction failed")
