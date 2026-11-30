"""AccurateRip results in EAC's report categories, without inferred confirmations."""

from collections import Counter

from openaudiocopy.core.jobs.model import (
    JobResult,
    PassResult,
    PassStatus,
    TrackResult,
    TrackStatus,
)
from openaudiocopy.core.models.disc import TrackKind
from openaudiocopy.core.models.operation import ExtractionOperation, ReadPass
from openaudiocopy.core.models.verification import (
    VerificationResult,
    VerificationStatus,
)

MAX_REFERENCE_LINES = 8
PRESSING_MATCH = "Matches another pressing"


def verification_lines(verification: VerificationResult) -> list[str]:
    shifted = pressing_lines(verification)
    if verification.pressing_verified:
        fixed = []
        if verification.status == VerificationStatus.VERIFIED:
            fixed = fixed_verification_lines(verification)
        return fixed + shifted
    lines = fixed_verification_lines(verification)
    if verification.pressings is not None and not verification.pressings.complete:
        lines.append(
            "     Some pressing offsets could not be checked: audio unavailable"
        )
    return lines


def pressing_lines(verification: VerificationResult) -> list[str]:
    search = verification.pressings
    if search is None:
        return []
    matches = tuple(m for m in search.matches if m.confidence > 0)
    # Not "accurately ripped": the audio agrees with a pressing whose samples
    # sit at another position than this drive's offset correction puts them.
    lines = [
        f"     {PRESSING_MATCH} (confidence {match.confidence})  "
        f"[{match.checksum:08X}]  (AR v1, offset {match.offset_frames:+d} samples)"
        for match in matches[:MAX_REFERENCE_LINES]
    ]
    if len(matches) > MAX_REFERENCE_LINES:
        lines.append(
            f"     {len(matches) - MAX_REFERENCE_LINES} additional matching offsets "
            "are recorded in the manifest"
        )
    return lines


def fixed_verification_lines(verification: VerificationResult) -> list[str]:
    status = verification.status
    if status == VerificationStatus.NOT_RUN:
        return []
    confirmed = tuple(match for match in verification.matches if match.confidence > 0)
    if (
        status == VerificationStatus.VERIFIED
        and confirmed
        and verification.coverage_complete is not False
    ):
        return [
            f"     Accurately ripped (confidence {match.confidence})  "
            f"[{match.checksum:08X}]  (AR v{match.version})"
            for match in confirmed
        ]
    if status == VerificationStatus.ABSENT:
        return ["     Track not present in AccurateRip database"]
    if verification.coverage_complete is False:
        return ["     Track not fully ripped for AccurateRip lookup"]
    if status == VerificationStatus.MISMATCH:
        lines = ["     Cannot be verified as accurate"]
        lines.extend(
            f"     Calculated [{value.checksum:08X}]  (AR v{value.version})"
            for value in verification.calculated
        )
        references = tuple(
            reference
            for reference in verification.references
            if reference.confidence > 0
        )
        lines.extend(
            f"     AccurateRip returned [{reference.checksum:08X}] "
            f"(confidence {reference.confidence})"
            for reference in references[:MAX_REFERENCE_LINES]
        )
        if len(references) > MAX_REFERENCE_LINES:
            lines.append(
                f"     {len(references) - MAX_REFERENCE_LINES} additional reference "
                "checksums are recorded in the manifest"
            )
        return lines
    if status == VerificationStatus.INCOMPLETE and verification.matches:
        return [
            "     AccurateRip: Incomplete; matching checksum has zero reported "
            "confirmations"
        ]
    if status == VerificationStatus.VERIFIED:
        # A contradictory supplied record is not verification of a successful match.
        return ["     AccurateRip: Incomplete; no confirmed match"]
    return [f"     AccurateRip: {status.value}"]


def report_pass(job: JobResult, track: TrackResult) -> PassResult | None:
    kind = ReadPass.TEST if job.operation == ExtractionOperation.TEST else ReadPass.COPY
    return track.pass_result(kind)


def _category(read: PassResult | None, track: TrackResult) -> str:
    if read is None:
        if track.status in (TrackStatus.CANCELLED, TrackStatus.SKIPPED):
            return "cancelled"
        return "incomplete"
    if read.status in (PassStatus.CANCELLED, PassStatus.SKIPPED):
        return "cancelled"
    if read.status != PassStatus.COMPLETE:
        return "incomplete"

    verification = read.accuraterip
    confirmed = any(match.confidence > 0 for match in verification.matches)
    complete = verification.coverage_complete is not False
    if complete and confirmed and verification.status == VerificationStatus.VERIFIED:
        return "verified"
    if verification.pressing_verified:
        # Agreement with a shifted pressing is evidence about the audio, but
        # the track did not verify where this drive's offset places it.
        return "pressing"
    if not complete:
        return "incomplete"
    if verification.status == VerificationStatus.VERIFIED:
        return "unconfirmed"
    if verification.status == VerificationStatus.MISMATCH:
        return "mismatch"
    if verification.status == VerificationStatus.ABSENT:
        return "absent"
    if verification.status == VerificationStatus.INCOMPLETE and verification.matches:
        return "unconfirmed"
    if verification.status == VerificationStatus.NOT_RUN:
        return "not_run"
    return "unavailable"


def _summary_track_lines(track: TrackResult, read: PassResult | None) -> list[str]:
    prefix = f"Track {track.number:2d}  "
    if read is None or read.status != PassStatus.COMPLETE:
        if _category(read, track) == "cancelled":
            return [prefix + "canceled"]
        return [prefix + "not ripped completely"]

    result = []
    for line in verification_lines(read.accuraterip):
        text = line.strip()
        if text == "Track not present in AccurateRip database":
            result.append(prefix + "not present in database")
        elif text == "Track not fully ripped for AccurateRip lookup":
            result.append(prefix + "not ripped completely")
        elif text.startswith(
            ("Accurately ripped", PRESSING_MATCH, "Cannot be verified")
        ):
            result.append(prefix + text[0].lower() + text[1:])
        elif not result:
            result.append(prefix + text)
        else:
            result.append(" " * len(prefix) + text)
    return result


def accuraterip_summary(job: JobResult, *, include_tracks: bool = True) -> list[str]:
    if not job.tracks or (job.details is not None and job.details.catalog is not None):
        return []
    reads = tuple(report_pass(job, track) for track in job.tracks)
    if not any(
        read.accuraterip.status != VerificationStatus.NOT_RUN
        for track in job.tracks
        for read in track.passes
    ):
        return []

    lines: list[str] = [""]
    if include_tracks:
        title = (
            "Source audio AccurateRip summary"
            if job.details
            and (job.details.normalization.enabled or job.details.trim_silence)
            else "AccurateRip summary"
        )
        lines += [title, ""]
        for track, read in zip(job.tracks, reads, strict=True):
            lines.extend(_summary_track_lines(track, read))
        lines.append("")

    categories = Counter(
        _category(read, track) for read, track in zip(reads, job.tracks, strict=True)
    )
    whole_disc = job.details is not None and {track.number for track in job.tracks} == {
        track.number
        for track in job.details.layout.tracks
        if track.kind == TrackKind.AUDIO
    }
    scope = "tracks" if whole_disc else "selected tracks"
    if categories["verified"] == len(reads):
        return lines + [f"All {scope} accurately ripped"]
    if categories["pressing"] == len(reads):
        return lines + [
            f"All {scope} match AccurateRip only at the offset of another pressing"
        ]
    if categories["absent"] == len(reads):
        return lines + [f"None of the {scope} are present in the AccurateRip database"]

    labels = (
        ("verified", "accurately ripped"),
        ("pressing", "matching another pressing at a shifted offset"),
        ("mismatch", "could not be verified as accurate"),
        ("absent", "not present in the AccurateRip database"),
        ("incomplete", "not fully ripped for AccurateRip lookup"),
        ("cancelled", "canceled"),
        ("unconfirmed", "with unconfirmed AccurateRip checksums"),
        ("unavailable", "with unavailable AccurateRip results"),
        ("not_run", "without an AccurateRip lookup"),
    )
    lines.extend(
        f"{categories[key]:2d} track(s) {label}"
        for key, label in labels
        if categories[key]
    )
    if categories["verified"] + categories["pressing"] == len(reads):
        conclusion = (
            f"All {scope} match AccurateRip, "
            "some only at the offset of another pressing"
        )
    elif categories["verified"]:
        conclusion = "Some tracks could not be verified as accurate"
    else:
        conclusion = "No tracks could be verified as accurate"
    lines += ["", conclusion]
    if categories["mismatch"] and not any(
        categories[key]
        for key in (
            "verified",
            "pressing",
            "incomplete",
            "cancelled",
            "unconfirmed",
            "unavailable",
            "not_run",
        )
    ):
        lines.append(
            "You may have a different pressing from the one(s) in the database"
        )
    return lines
