"""Recovery reports distinguish shifted matches from original-alignment results."""

import pytest

from openaudiocopy.core.models.database_recovery import DatabaseRecovery
from openaudiocopy.core.models.verification import (
    PressingMatch,
    PressingSearch,
    VerificationResult,
    VerificationStatus,
)
from openaudiocopy.outputs.report_paths import ReportPaths
from openaudiocopy.outputs.report_recovery import recovery_text


def report(result: VerificationResult) -> str:
    return recovery_text(
        DatabaseRecovery(
            status="Completed",
            detail="Recovered output checked.",
            method="AccurateRip",
            accuraterip=((1, result),),
        ),
        ReportPaths(root=None),
    )


def test_recovery_reports_each_confirmed_pressing_with_checksum_and_offset() -> None:
    result = VerificationResult(
        status=VerificationStatus.MISMATCH,
        coverage_complete=True,
        pressings=PressingSearch(
            radius=2939,
            checked_offsets=5878,
            matches=(
                PressingMatch(offset_frames=-47, checksum=0x12345678, confidence=12),
                PressingMatch(offset_frames=113, checksum=0x90ABCDEF, confidence=9),
                PressingMatch(offset_frames=200, checksum=0x11111111, confidence=0),
            ),
        ),
    )

    text = report(result)
    assert "Track  1: AccurateRip Verified at offset" in text
    assert (
        "Accurately ripped (confidence 12)  [12345678]  (AR v1, offset -47 samples)"
    ) in text
    assert (
        "Accurately ripped (confidence 9)  [90ABCDEF]  (AR v1, offset +113 samples)"
    ) in text
    assert "confidence 0" not in text
    assert "offset +200" not in text
    assert "AccurateRip Mismatched" not in text


@pytest.mark.parametrize("confidence", (None, 0))
def test_recovery_needs_a_confirmed_pressing_to_change_the_reported_status(
    confidence: int | None,
) -> None:
    matches = ()
    if confidence is not None:
        matches = (
            PressingMatch(
                offset_frames=113, checksum=0x12345678, confidence=confidence
            ),
        )
    result = VerificationResult(
        status=VerificationStatus.MISMATCH,
        coverage_complete=True,
        pressings=PressingSearch(radius=2939, checked_offsets=5878, matches=matches),
    )

    text = report(result)
    assert "Track  1: AccurateRip Mismatched" in text
    assert "Cannot be verified as accurate" in text
    assert "Verified at offset" not in text
    assert "Accurately ripped" not in text
