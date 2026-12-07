"""The CUETools DB plugin's EAC report section, for the copy pass.

The plugin (V2.2.6) writes the disc's TOC identifier with "found" or the
database status, then a table by audio-track ordinal. OpenAudioCopy keeps the
plugin's name only in EAC compatibility mode.
"""

from openaudiocopy.core.models.operation import ReadPass
from openaudiocopy.core.models.verification import VerificationStatus
from openaudiocopy.core.verification.ctdb.model import (
    CTDBDifferenceRegion,
    CTDBPassResult,
    CTDBTrackResult,
)
from openaudiocopy.core.verification.ctdb.submission import (
    SubmissionResult,
    SubmissionState,
)

from .report_native import NativeNotes
from .report_paths import ReportPaths

PLUGIN_NAME = "CUETools DB Plugin V2.2.6"
SECTION_NAME = "CUETools DB verification"
# The plugin logs the server's answer, or the error that stopped the request.
SERVER_ANSWERS = (
    SubmissionState.SENT,
    SubmissionState.REFUSED,
    SubmissionState.FAILED,
)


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
    if (track.status == VerificationStatus.VERIFIED and track.confidence > 0) or (
        track.differences
    ):
        return _alternatives(track, total)
    return f"({0:{width}d}/{total}) No match"


def _recoverable(result: CTDBPassResult) -> bool:
    """The plugin's advice when a recoverable record outweighs matching ones."""
    matching = sum(match.confidence for match in result.matches)
    recoverable = max(
        (
            difference.confidence
            for track in result.tracks
            for difference in track.differences
        ),
        default=-1,
    )
    return recoverable > matching


def ctdb_lines(
    results: tuple[CTDBPassResult, ...],
    *,
    compatible: bool,
    paths: ReportPaths | None = None,
    submission: SubmissionResult | None = None,
) -> list[str]:
    """The copy pass's CUETools DB section, as the EAC plugin writes it.

    The plugin writes nothing when the copy did not read the whole disc in
    sequence, so an incomplete or partial pass gets no section here.
    """
    paths = paths or ReportPaths(None)
    copy = next((r for r in results if r.kind == ReadPass.COPY), None)
    if copy is None or copy.status in (
        VerificationStatus.NOT_RUN,
        VerificationStatus.INCOMPLETE,
    ):
        return []

    name = PLUGIN_NAME if compatible else SECTION_NAME
    lines = ["", f"---- {name}", ""]
    if copy.database_entries == 0 or copy.status == VerificationStatus.ABSENT:
        state = "disk not present in database"
    elif copy.database_entries is not None:
        state = "found"
    else:
        state = "database access error: " + paths.diagnostic(copy.detail)
    lines.append(f"[CTDB TOCID: {copy.disc_id or ''}] {state}")
    if submission is not None and submission.state in SERVER_ANSWERS:
        lines.append("Submit result: " + paths.diagnostic(submission.message))

    if state == "found" and copy.total_confidence > 0 and copy.tracks:
        lines.append("Track | CTDB Status")
        lines.extend(
            f" {ordinal:2d}   | " + _track_status(track, copy.total_confidence)
            for ordinal, track in enumerate(copy.tracks, 1)
        )
        if _recoverable(copy):
            lines.append(
                "If you are sure that your rip contains errors, "
                "you can use CUETools to repair it."
            )
    return lines


def native_ctdb_notes(
    results: tuple[CTDBPassResult, ...],
    paths: ReportPaths,
    notes: NativeNotes,
    submission: SubmissionResult | None = None,
) -> None:
    """What the plugin's section does not say: other passes, analysis limits
    and a submission that was never sent."""
    if submission is not None and submission.state not in SERVER_ANSWERS:
        notes.item(
            "CUETools DB submission",
            f"Not sent ({submission.state.value.lower()}): {submission.message}",
        )
    for result in results:
        if result.status == VerificationStatus.NOT_RUN:
            continue
        heading = f"CUETools DB {result.kind.value.lower()} pass"
        if (
            result.kind != ReadPass.COPY
            or result.status == VerificationStatus.INCOMPLETE
        ):
            notes.item(heading, f"Result: {result.status.value}")
            notes.item(heading, paths.diagnostic(result.detail))
            if result.tracks and result.database_entries and result.total_confidence:
                for ordinal, track in enumerate(result.tracks, 1):
                    notes.item(
                        heading,
                        f"Track {ordinal:2d}: "
                        + _track_status(track, result.total_confidence),
                    )
        if result.database_entries and result.total_confidence == 0:
            notes.item(heading, "No positive-confidence CTDB records are available.")
        if any(item.status == "limited" for item in result.localization):
            notes.item(
                heading, "Difference analysis incomplete: automatic limit reached."
            )
        if any(item.status == "unavailable" for item in result.localization):
            notes.item(
                heading,
                "Some CTDB recovery data was unavailable for difference analysis.",
            )
        if any(item.status == "unresolved" for item in result.localization):
            notes.item(
                heading,
                "Some differences could not be localized with the recovery data.",
            )
