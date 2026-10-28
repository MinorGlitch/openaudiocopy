"""CTDB plugin table conventions, with explicit pass and coverage boundaries."""

from openaudiocopy.core.models.verification import VerificationStatus
from openaudiocopy.core.verification.ctdb.model import (
    CTDBDifferenceRegion,
    CTDBPassResult,
    CTDBTrackResult,
)

from .report_paths import ReportPaths


def _time(sector: int) -> str:
    seconds, frames = divmod(sector, 75)
    minutes, seconds = divmod(seconds, 60)
    return f"{minutes:02d}:{seconds:02d}:{frames:02d}"


def _positions(regions: tuple[CTDBDifferenceRegion, ...], grouping: int) -> str:
    groups: list[tuple[int, int]] = []
    for region in regions:
        if groups and region.start_word - (groups[-1][1] - 1) < grouping:
            groups[-1] = (groups[-1][0], region.end_word)
        else:
            groups.append((region.start_word, region.end_word))
    values = []
    for start, end in groups:
        first, last = start // 1176, (end - 1) // 1176
        text = _time(first)
        if last != first:
            text += "-" + _time(last)
        values.append(text)
    return ",".join(values)


def _alternatives(track: CTDBTrackResult, total: int) -> str:
    grouping = 5880
    while True:
        choices = []
        if track.confidence > 0:
            choices.append((track.confidence, "accurately ripped"))
        for difference in track.differences:
            message = f"differs in {difference.affected_samples} samples"
            if grouping < 188160:
                message += " @" + _positions(difference.regions, grouping)
            choices.append((difference.confidence, message))

        width = min(3, len(str(total)))
        first_confidence, first_message = choices[0]
        first_message = first_message[0].upper() + first_message[1:]
        parts = [f"({first_confidence:{width}d}/{total}) {first_message}"]
        parts.extend(f"({value}/{total}) {text}" for value, text in choices[1:])
        result = ", or ".join(parts)
        if len(result) <= 1024 or grouping >= 188160:
            return result if len(result) <= 1024 else result[:1024] + "..."
        grouping *= 2


def _track_status(track: CTDBTrackResult, total: int) -> str:
    width = min(3, len(str(total)))
    confidence = track.confidence
    if (track.status == VerificationStatus.VERIFIED and confidence > 0) or (
        track.differences
    ):
        return _alternatives(track, total)
    if track.status == VerificationStatus.MISMATCH:
        return f"({0:{width}d}/{total}) No match"
    if track.status == VerificationStatus.INCOMPLETE:
        return "Verification incomplete"
    if track.status == VerificationStatus.UNAVAILABLE:
        return "Not verified; no independent track checksum available"
    return track.status.value


def ctdb_lines(
    results: tuple[CTDBPassResult, ...], *, paths: ReportPaths | None = None
) -> list[str]:
    paths = paths or ReportPaths(None)
    active = tuple(r for r in results if r.status != VerificationStatus.NOT_RUN)
    if not active:
        return []
    lines = ["", "---- CUETools DB verification"]
    for result in active:
        lines += ["", f"{result.kind.value} pass: {result.status.value}"]
        if result.database_entries == 0 or result.status == VerificationStatus.ABSENT:
            state = "disk not present in database"
        elif result.database_entries is not None:
            state = "found"
        elif result.status == VerificationStatus.INCOMPLETE:
            state = "verification incomplete"
        else:
            state = "database access unavailable"
        if result.disc_id is not None:
            lines.append(f"[CTDB TOCID: {result.disc_id}] {state}")

        if result.database_entries and result.total_confidence > 0 and result.tracks:
            lines.append("Track | CTDB Status")
            lines.extend(
                f" {track.number:2d}   | "
                + _track_status(track, result.total_confidence)
                for track in result.tracks
            )
        elif result.database_entries and result.total_confidence == 0:
            lines.append("No positive-confidence CTDB records are available.")
        if any(item.status == "limited" for item in result.localization):
            lines.append("Difference analysis incomplete: automatic limit reached.")
        if any(item.status == "unavailable" for item in result.localization):
            lines.append(
                "Some CTDB recovery data was unavailable for difference analysis."
            )
        if any(item.status == "unresolved" for item in result.localization):
            lines.append(
                "Some differences could not be localized with the recovery data."
            )
        if result.status in (
            VerificationStatus.INCOMPLETE,
            VerificationStatus.UNAVAILABLE,
        ):
            lines.append(paths.diagnostic(result.detail))
    return lines
