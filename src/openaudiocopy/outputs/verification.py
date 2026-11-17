"""JSON verification results include performed checks and available reference data."""

from dataclasses import asdict
from typing import Any

from openaudiocopy.core.models.verification import VerificationResult
from openaudiocopy.core.verification.ctdb.model import CTDBPassResult, CTDBResult


def accuraterip_document(result: VerificationResult) -> dict[str, Any]:
    document: dict[str, Any] = {"status": result.status, "detail": result.detail}
    for name, value in (
        ("source_sha256", result.source_sha256),
        ("disc_id", result.disc_id),
        ("coverage_complete", result.coverage_complete),
    ):
        if value is not None:
            document[name] = value
    for name, records in (
        ("matches", result.matches),
        ("calculated", result.calculated),
        ("references", result.references),
    ):
        if records:
            document[name] = [asdict(record) for record in records]
    if result.pressings is not None:
        document["pressings"] = asdict(result.pressings)
    return document


def ctdb_document(result: CTDBResult) -> dict[str, Any]:
    document: dict[str, Any] = {"status": result.status, "detail": result.detail}
    if isinstance(result, CTDBPassResult):
        document["kind"] = result.kind
    for name, value in (
        ("disc_id", result.disc_id),
        ("source_sha256", result.source_sha256),
        ("crc32", result.crc32),
        ("database_entries", result.database_entries),
    ):
        if value is not None:
            document[name] = value
    if result.database_entries is not None or result.total_confidence:
        document["total_confidence"] = result.total_confidence
    if result.checksum_window is not None:
        document["checksum_window"] = asdict(result.checksum_window)
    for name, records in (
        ("matches", result.matches),
        ("localization", result.localization),
        ("comparison_offsets", result.comparison_offsets),
    ):
        if records:
            document[name] = [asdict(record) for record in records]
    if result.tracks:
        tracks = []
        for track in result.tracks:
            saved: dict[str, Any] = {"number": track.number, "status": track.status}
            if track.detail:
                saved["detail"] = track.detail
            if track.matches:
                saved["matches"] = [asdict(match) for match in track.matches]
            if track.differences:
                saved["differences"] = [asdict(item) for item in track.differences]
            tracks.append(saved)
        document["tracks"] = tracks
    return document
