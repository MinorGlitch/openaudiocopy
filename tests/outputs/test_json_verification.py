"""Short reports must distinguish absent measurements from measured zeroes."""

from openaudiocopy.core.models.verification import (
    PressingSearch,
    VerificationResult,
    VerificationStatus,
)
from openaudiocopy.core.verification.ctdb.model import CTDBResult
from openaudiocopy.outputs.verification import accuraterip_document, ctdb_document


def test_unmeasured_values_are_absent_but_zero_and_false_are_preserved() -> None:
    unavailable = ctdb_document(CTDBResult(VerificationStatus.UNAVAILABLE, "Offline"))
    assert unavailable == {"status": "Unavailable", "detail": "Offline"}

    absent = ctdb_document(
        CTDBResult(
            status=VerificationStatus.ABSENT,
            detail="Disc absent",
            crc32=0,
            database_entries=0,
            total_confidence=0,
        )
    )
    assert absent["crc32"] == 0
    assert absent["database_entries"] == 0
    assert absent["total_confidence"] == 0

    incomplete = accuraterip_document(
        VerificationResult(
            status=VerificationStatus.INCOMPLETE,
            coverage_complete=False,
        )
    )
    assert incomplete["coverage_complete"] is False
    assert "coverage_complete" not in accuraterip_document(VerificationResult())


def test_a_pressing_search_without_matches_keeps_its_measured_coverage() -> None:
    document = accuraterip_document(
        VerificationResult(
            status=VerificationStatus.MISMATCH,
            pressings=PressingSearch(radius=100, checked_offsets=199),
        )
    )
    assert document["pressings"] == {
        "radius": 100,
        "checked_offsets": 199,
        "matches": (),
    }
