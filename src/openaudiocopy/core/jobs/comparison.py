"""Compare two completed reads without conflating agreement with verification."""

from openaudiocopy.core.models.checksums import (
    ChecksumAlgorithm,
    ChecksumComparison,
    compare_checksums,
)
from openaudiocopy.core.models.operation import ReadPass

from .model import FilePassResult, PassComparison, PassStatus, TrackResult


def compare_passes(track: TrackResult) -> PassComparison:
    test = track.pass_result(ReadPass.TEST)
    copy = track.pass_result(ReadPass.COPY)
    if test is None or copy is None:
        return PassComparison.NOT_RUN
    if (
        test.status != PassStatus.COMPLETE
        or copy.status != PassStatus.COMPLETE
        or test.missing_ranges
        or copy.missing_ranges
    ):
        return PassComparison.INCOMPLETE

    comparisons = []
    for algorithm in (ChecksumAlgorithm.CRC32, ChecksumAlgorithm.SHA256):
        left = next(
            (c for c in test.checksums if c.definition.algorithm == algorithm), None
        )
        right = next(
            (c for c in copy.checksums if c.definition.algorithm == algorithm), None
        )
        if left is None or right is None:
            return PassComparison.NOT_COMPARABLE
        comparisons.append(compare_checksums(left, right))
    if ChecksumComparison.NOT_COMPARABLE in comparisons:
        return PassComparison.NOT_COMPARABLE
    if ChecksumComparison.MISMATCH in comparisons:
        return PassComparison.MISMATCH
    if not test.independent or not copy.independent:
        return PassComparison.UNCONFIRMED
    return PassComparison.MATCH


def comparison_warning(track: TrackResult) -> str:
    """The run's warning about a track whose Test and Copy do not match."""
    return f"Track {track.number:02d} Test & Copy: {track.comparison.value}"


def compare_file_passes(
    passes: tuple[FilePassResult, ...],
    tracks: tuple[TrackResult, ...],
) -> PassComparison:
    test = next((p for p in passes if p.kind == ReadPass.TEST), None)
    copy = next((p for p in passes if p.kind == ReadPass.COPY), None)
    if test is None or copy is None:
        return PassComparison.NOT_RUN
    if any(p.status != PassStatus.COMPLETE or p.digest is None for p in (test, copy)):
        return PassComparison.INCOMPLETE
    reads = [
        track.pass_result(kind)
        for track in tracks
        for kind in (ReadPass.TEST, ReadPass.COPY)
    ]
    if any(
        read is None or read.status != PassStatus.COMPLETE or read.missing_ranges
        for read in reads
    ):
        return PassComparison.INCOMPLETE
    if (test.source_digest or test.digest) != (copy.source_digest or copy.digest):
        return PassComparison.MISMATCH
    if test.digest != copy.digest:
        return PassComparison.MISMATCH
    if not all(read is not None and read.independent for read in reads):
        return PassComparison.UNCONFIRMED
    return PassComparison.MATCH
