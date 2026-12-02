"""AccurateRip results in EAC's line forms and summary, without inferred matches.

EAC writes one AccurateRip line per track and counts five categories. What
OpenAudioCopy knows beyond them (matches at another pressing's offset, every
database record, unavailable lookups) is written to its own report section.
"""

from collections import Counter
from dataclasses import dataclass
from enum import StrEnum

from openaudiocopy.core.jobs.model import JobResult, PassResult, PassStatus, TrackResult
from openaudiocopy.core.models.operation import ExtractionOperation, ReadPass
from openaudiocopy.core.models.verification import (
    VerificationResult,
    VerificationStatus,
)

from .report_native import NativeNotes
from .report_paths import ReportPaths

MAX_REFERENCE_LINES = 8


class AccurateRipCategory(StrEnum):
    """EAC's summary categories, in the order of its count lines."""

    ACCURATE = "track(s) accurately ripped"
    MISMATCH = "track(s) could not be verified as accurate"
    NOT_PRESENT = "track(s) not present in the AccurateRip database"
    NOT_FULLY_RIPPED = "track(s) not fully ripped for AccurateRip lookup"
    CANCELED = "track(s) canceled"


@dataclass(frozen=True, slots=True)
class AccurateRipOutcome:
    """One track's AccurateRip result in EAC's terms."""

    number: int
    category: AccurateRipCategory
    confidence: int = 0
    checksum: int = 0
    database_checksum: int = 0
    version: int = 2


def report_pass(job: JobResult, track: TrackResult) -> PassResult | None:
    kind = ReadPass.TEST if job.operation == ExtractionOperation.TEST else ReadPass.COPY
    return track.pass_result(kind)


def accuraterip_active(job: JobResult) -> bool:
    return any(
        read.accuraterip.status != VerificationStatus.NOT_RUN
        for track in job.tracks
        for read in track.passes
    )


def _calculated(verification: VerificationResult, version: int) -> int:
    return next(
        (item.checksum for item in verification.calculated if item.version == version),
        0,
    )


def _verification_outcome(
    number: int, verification: VerificationResult
) -> AccurateRipOutcome | None:
    status = verification.status
    if verification.coverage_complete is False:
        return AccurateRipOutcome(number, AccurateRipCategory.NOT_FULLY_RIPPED)

    confirmed = [match for match in verification.matches if match.confidence > 0]
    if status == VerificationStatus.VERIFIED and confirmed:
        best = {match.version: match for match in confirmed}
        # One line per track: version 2, unless version 1 has more confirmations.
        chosen = best.get(2) or best[1]
        if 1 in best and best[1].confidence > chosen.confidence:
            chosen = best[1]
        return AccurateRipOutcome(
            number,
            AccurateRipCategory.ACCURATE,
            confidence=chosen.confidence,
            checksum=chosen.checksum,
            version=chosen.version,
        )
    if status == VerificationStatus.MISMATCH and verification.references:
        first = verification.references[0]
        version = 2 if _calculated(verification, 2) else 1
        return AccurateRipOutcome(
            number,
            AccurateRipCategory.MISMATCH,
            confidence=first.confidence,
            checksum=_calculated(verification, version),
            database_checksum=first.checksum,
            version=version,
        )
    # A record with zero confirmations is reported as not present, as EAC does.
    if status == VerificationStatus.ABSENT or verification.matches:
        return AccurateRipOutcome(number, AccurateRipCategory.NOT_PRESENT)
    if status == VerificationStatus.VERIFIED:
        return AccurateRipOutcome(number, AccurateRipCategory.NOT_PRESENT)
    return None


def track_outcome(job: JobResult, track: TrackResult) -> AccurateRipOutcome | None:
    """EAC's category of a track; None when no lookup result exists for it."""
    read = report_pass(job, track)
    if read is None or read.status != PassStatus.COMPLETE:
        return AccurateRipOutcome(track.number, AccurateRipCategory.CANCELED)
    return _verification_outcome(track.number, read.accuraterip)


def accuraterip_line(outcome: AccurateRipOutcome) -> str:
    """The ordinary track block's AccurateRip line."""
    category = outcome.category
    if category == AccurateRipCategory.ACCURATE:
        return (
            f"     Accurately ripped (confidence {outcome.confidence})  "
            f"[{outcome.checksum:08X}]  (AR v{outcome.version})"
        )
    if category == AccurateRipCategory.MISMATCH:
        return (
            f"     Cannot be verified as accurate (confidence {outcome.confidence})  "
            f"[{outcome.checksum:08X}], AccurateRip returned "
            f"[{outcome.database_checksum:08X}]  (AR v{outcome.version})"
        )
    if category == AccurateRipCategory.NOT_PRESENT:
        return "     Track not present in AccurateRip database"
    return "     Track not fully ripped for AccurateRip lookup"


def summary_track_line(outcome: AccurateRipOutcome) -> str:
    """A range or index report's per-track AccurateRip summary line."""
    prefix = f"Track {outcome.number:2d}  "
    category = outcome.category
    if category == AccurateRipCategory.ACCURATE:
        return (
            prefix + f"accurately ripped (confidence {outcome.confidence})  "
            f"[{outcome.checksum:08X}]  (AR v{outcome.version})"
        )
    if category == AccurateRipCategory.MISMATCH:
        return (
            prefix + f"cannot be verified as accurate (confidence "
            f"{outcome.confidence})  [{outcome.checksum:08X}], AccurateRip returned "
            f"[{outcome.database_checksum:08X}]  (AR v{outcome.version})"
        )
    if category == AccurateRipCategory.NOT_PRESENT:
        return prefix + "not present in database"
    return prefix + "not ripped completely"


def summary_lines(
    outcomes: tuple[AccurateRipOutcome, ...], *, errors: bool
) -> list[str]:
    """EAC's AccurateRip conclusion, with count lines when categories differ."""
    counts = Counter(outcome.category for outcome in outcomes)
    present = len(counts)
    count_lines = [
        f"{counts[category]:2d} {category.value}"
        for category in AccurateRipCategory
        if counts[category]
    ]
    accurate = counts[AccurateRipCategory.ACCURATE]
    if accurate and present == 1:
        return ["All tracks accurately ripped"]
    if counts[AccurateRipCategory.NOT_PRESENT] and present == 1:
        return ["None of the tracks are present in the AccurateRip database"]

    if counts[AccurateRipCategory.MISMATCH] and not accurate:
        lines = []
        if present > 1:
            lines += [*count_lines, ""]
        lines.append("No tracks could be verified as accurate")
        if not (
            errors
            or counts[AccurateRipCategory.CANCELED]
            or counts[AccurateRipCategory.NOT_FULLY_RIPPED]
        ):
            lines.append(
                "You may have a different pressing from the one(s) in the database"
            )
        return lines

    if present == 1:
        return ["No tracks could be verified as accurate"]
    conclusion = "No tracks could be verified as accurate"
    if accurate:
        conclusion = "Some tracks could not be verified as accurate"
    return [*count_lines, "", conclusion]


def pressing_lines(verification: VerificationResult) -> list[str]:
    search = verification.pressings
    if search is None:
        return []
    matches = tuple(m for m in search.matches if m.confidence > 0)
    # Not "accurately ripped": the audio agrees with a pressing whose samples
    # sit at another position than this drive's offset correction puts them.
    lines = [
        f"Matches another pressing (confidence {match.confidence})  "
        f"[{match.checksum:08X}]  (AR v1, offset {match.offset_frames:+d} samples)"
        for match in matches[:MAX_REFERENCE_LINES]
    ]
    if len(matches) > MAX_REFERENCE_LINES:
        lines.append(
            f"{len(matches) - MAX_REFERENCE_LINES} additional matching offsets "
            "are recorded in the manifest"
        )
    if not search.complete:
        lines.append("Some pressing offsets could not be checked: audio unavailable")
    return lines


def _native_detail(verification: VerificationResult, paths: ReportPaths) -> list[str]:
    status = verification.status
    if status == VerificationStatus.NOT_RUN:
        return []
    lines = []
    if status == VerificationStatus.MISMATCH:
        lines.extend(
            f"Calculated [{value.checksum:08X}]  (AR v{value.version})"
            for value in verification.calculated
        )
        references = verification.references
        lines.extend(
            f"AccurateRip returned [{reference.checksum:08X}] "
            f"(confidence {reference.confidence})"
            for reference in references[:MAX_REFERENCE_LINES]
        )
        if len(references) > MAX_REFERENCE_LINES:
            lines.append(
                f"{len(references) - MAX_REFERENCE_LINES} additional reference "
                "checksums are recorded in the manifest"
            )
    elif status == VerificationStatus.INCOMPLETE and verification.matches:
        lines.append("AccurateRip: matching checksum has zero reported confirmations")
    elif status == VerificationStatus.VERIFIED and not any(
        match.confidence > 0 for match in verification.matches
    ):
        lines.append("AccurateRip: incomplete; no confirmed match")
    elif _verification_outcome(0, verification) is None:
        # No EAC line: the lookup itself gave no result for this track.
        detail = paths.diagnostic(verification.detail)
        lines.append(f"AccurateRip: {status.value}: {detail}")
    return lines + pressing_lines(verification)


def native_accuraterip_notes(
    job: JobResult, heading: str, track: TrackResult, notes: NativeNotes
) -> None:
    read = report_pass(job, track)
    if read is None or read.status != PassStatus.COMPLETE:
        return
    for line in _native_detail(read.accuraterip, ReportPaths.for_job(job)):
        notes.item(heading, line)


def native_summary(
    job: JobResult, tracks: tuple[TrackResult, ...], notes: NativeNotes
) -> None:
    """Count what EAC's five categories leave out."""
    pressing = 0
    unavailable = 0
    for track in tracks:
        read = report_pass(job, track)
        if read is None or read.status != PassStatus.COMPLETE:
            continue
        verification = read.accuraterip
        if verification.pressing_verified and not any(
            match.confidence > 0 for match in verification.matches
        ):
            pressing += 1
        elif (
            verification.status != VerificationStatus.NOT_RUN
            and _verification_outcome(track.number, verification) is None
        ):
            unavailable += 1
    lines = []
    if pressing:
        lines.append(
            f"{pressing:2d} track(s) matching another pressing at a shifted offset"
        )
    if unavailable:
        lines.append(f"{unavailable:2d} track(s) with unavailable AccurateRip results")
    if lines:
        notes.summary(["AccurateRip", *lines])
