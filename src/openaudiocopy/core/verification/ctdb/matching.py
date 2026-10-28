"""A match needs complete observed audio, CRC and syndrome agreement."""

from dataclasses import replace

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.verification import VerificationStatus

from .accumulator import CTDBAccumulator
from .disc import MAX_OFFSET
from .model import CTDBDatabase, CTDBMatch, CTDBPassResult
from .offsets import comparison_offsets


def match_disc(
    audio: CTDBAccumulator,
    database: CTDBDatabase,
    result: CTDBPassResult,
    cancel: CancellationToken,
) -> CTDBPassResult:
    result = replace(
        result,
        matches=(),
        database_entries=len(database.entries),
        total_confidence=sum(entry.confidence for entry in database.entries),
    )
    candidates: dict[int, list[int]] = {}
    complete = True
    for offset in range(-MAX_OFFSET, MAX_OFFSET + 1):
        if offset % 256 == 0:
            cancel.check()
        if audio.complete(offset):
            candidates.setdefault(audio.crc(offset), []).append(offset)
        else:
            complete = False

    matches = []
    unconfirmed = False
    for entry in database.entries:
        offsets = []
        for offset in candidates.get(entry.crc32, ()):
            cancel.check()
            if audio.syndrome(offset)[: len(entry.syndrome)] == entry.syndrome:
                offsets.append(offset)
                if len(offsets) == 2:
                    break
        if offsets:
            if entry.confidence == 0:
                unconfirmed = True
                continue
            matches.append(
                CTDBMatch(
                    entry_id=entry.identifier,
                    confidence=entry.confidence,
                    offset_frames=offsets[0] if len(offsets) == 1 else None,
                    crc32=entry.crc32,
                )
            )

    confirmed = {match.entry_id for match in matches}
    result = replace(
        result,
        comparison_offsets=comparison_offsets(
            audio,
            tuple(
                entry
                for entry in database.entries
                if entry.track_crcs and entry.identifier not in confirmed
            ),
            cancel,
        ),
    )
    if matches:
        return replace(
            result,
            status=VerificationStatus.VERIFIED,
            detail="Complete CTDB window matches CRC and verification signatures. "
            + result.detail,
            matches=tuple(matches),
        )
    if not complete or unconfirmed:
        return replace(
            result,
            status=VerificationStatus.INCOMPLETE,
            detail=(
                "Matching CTDB records have no positive confidence. "
                if unconfirmed
                else "Unavailable samples prevent a complete CTDB offset search. "
            )
            + result.detail,
        )
    return replace(
        result,
        status=VerificationStatus.MISMATCH,
        detail="No CTDB record matches within the supported offset window. "
        + result.detail,
    )
