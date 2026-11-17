"""Match complete v1/v2 checksums at the caller's fixed sample correction.

Confidence is the largest reported count for a matching record, never a sum.
Zero is a valid calculated checksum; a zero-count, zero-CRC record is only a
placeholder. These results must not be used to choose an automatic offset:
that separate operation must exclude zero checksums when choosing an offset.
"""

from openaudiocopy.core.models.verification import (
    VerificationChecksum,
    VerificationMatch,
    VerificationReference,
    VerificationResult,
    VerificationStatus,
)
from openaudiocopy.core.pcm.accuraterip import AccurateRipDigest

from .records import AccurateRipDatabase


def calculated_checksums(digest: AccurateRipDigest) -> tuple[VerificationChecksum, ...]:
    return (VerificationChecksum(1, digest.v1), VerificationChecksum(2, digest.v2))


def match_track(
    database: AccurateRipDatabase,
    audio_track: int,
    digest: AccurateRipDigest,
) -> VerificationResult:
    if not 1 <= audio_track <= database.disc.tracks:
        raise ValueError("Audio-track ordinal is outside the AccurateRip descriptor")

    if not digest.complete:
        return VerificationResult(
            VerificationStatus.INCOMPLETE,
            "The AccurateRip checksum window contains unavailable audio or is empty",
            source_sha256=database.source_sha256,
            disc_id=database.disc.filename,
            calculated=calculated_checksums(digest),
            coverage_complete=False,
        )

    records = tuple(
        record
        for record in database.tracks[audio_track - 1]
        if record.confidence > 0 or record.checksum != 0
    )
    matches = []
    references: dict[int, int] = {}
    for record in records:
        if record.confidence > 0:
            references[record.checksum] = max(
                references.get(record.checksum, 0), record.confidence
            )

    for version, checksum in ((1, digest.v1), (2, digest.v2)):
        confidence = max(
            (record.confidence for record in records if record.checksum == checksum),
            default=None,
        )

        if confidence is not None:
            matches.append(VerificationMatch(version, checksum, confidence))

    if any(match.confidence > 0 for match in matches):
        status = VerificationStatus.VERIFIED
        detail = (
            "The complete AccurateRip checksum window matches the database response"
        )
    elif matches:
        status = VerificationStatus.INCOMPLETE
        detail = "Matching checksum has zero reported confirmations"
    elif any(record.confidence > 0 for record in records):
        status = VerificationStatus.MISMATCH
        detail = "Neither checksum matches the available AccurateRip records"
    else:
        status = VerificationStatus.ABSENT
        detail = "No confirmed AccurateRip records for this disc and track"

    return VerificationResult(
        status,
        detail,
        tuple(matches),
        database.source_sha256,
        database.disc.filename,
        calculated=calculated_checksums(digest),
        references=tuple(
            VerificationReference(checksum=checksum, confidence=confidence)
            for checksum, confidence in sorted(
                references.items(), key=lambda item: (-item[1], item[0])
            )
        ),
        coverage_complete=True,
    )
