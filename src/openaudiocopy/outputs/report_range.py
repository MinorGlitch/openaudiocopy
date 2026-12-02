"""EAC's range report for a range or a disc image: one item for the whole file."""

from openaudiocopy.core.jobs.model import FilePassResult, JobResult
from openaudiocopy.core.models.encoding import OutputPreset
from openaudiocopy.core.models.output import OutputMode
from openaudiocopy.core.models.units import FRAMES_PER_SECTOR

from .report_accuraterip import (
    accuraterip_active,
    native_accuraterip_notes,
    native_summary,
    summary_lines,
    summary_track_line,
    track_outcome,
)
from .report_data_boundary import data_boundary_notes
from .report_errors import ReportTally
from .report_files import output_path
from .report_items import (
    Item,
    crc_lines,
    file_digest,
    item_aborted,
    length_lines,
    measured_lines,
    native_item_notes,
    position_findings,
    write_error_lines,
)
from .report_native import NativeNotes
from .report_paths import ReportPaths


def _range_item(job: JobResult, passes: tuple[FilePassResult, ...]) -> Item:
    file = passes[0].file
    numbers = {span.track_number for span in file.spans}
    tracks = tuple(track for track in job.tracks if track.number in numbers)
    return Item("Range", (file,), passes, tracks)


def _selected_range(job: JobResult, item: Item) -> str:
    """EAC names the sectors only of a range the user selected."""
    if job.details is None or job.details.output_mode != OutputMode.RANGE:
        return "Selected range"
    spans = item.files[0].spans
    first = spans[0].source.start // FRAMES_PER_SECTOR
    last = (spans[-1].source.end - 1) // FRAMES_PER_SECTOR
    return f"Selected range   (Sectors {first}-{last})"


def range_report(
    job: JobResult,
    preset: OutputPreset | None,
    tally: ReportTally,
    notes: NativeNotes,
) -> list[str]:
    groups: dict[str, list[FilePassResult]] = {}
    for result in job.file_passes:
        groups.setdefault(result.file.filename, []).append(result)
    items = [_range_item(job, tuple(passes)) for passes in groups.values()]

    lines = ["Range status and errors", ""]
    for item in items:
        file = item.files[0]
        paths = ReportPaths.for_job(job)
        lines += [
            _selected_range(job, item),
            "",
            f"     Filename {paths.file(output_path(job, file, preset))}",
            "",
        ]
        if job.details is not None:
            data_boundary_notes(
                job.details.layout,
                file.spans,
                item.heading,
                notes,
                with_sectors=False,
            )
        native_item_notes(job, item, preset, notes)

        positions = position_findings(job, item, tally)
        lines.extend(positions)
        # An aborted range ends the report without its summaries.
        if item_aborted(job, item, preset, tally):
            return lines + ["     Copy aborted", "", "End of status report"]

        errors, finished = length_lines(job, item, tally)
        lines.extend(errors)
        lines.extend(write_error_lines(job, item, preset, tally))
        lines.extend(measured_lines(job, item, "Range"))
        lines.extend(
            crc_lines(job, item, lambda kind, item=item: file_digest(item, kind))
        )
        finished = finished or bool(positions)
        lines.append("     Copy finished" if finished else "     Copy OK")

    tally.finish(job)
    lines += ["", tally.summary_line()]
    tracks = tuple(track for item in items for track in item.tracks)
    outcomes = tuple(
        outcome
        for track in tracks
        if (outcome := track_outcome(job, track)) is not None
    )
    if accuraterip_active(job):
        if outcomes:
            lines += ["", " ", "AccurateRip summary", " "]
            lines.extend(summary_track_line(outcome) for outcome in outcomes)
            lines += [" ", *summary_lines(outcomes, errors=tally.errors)]
        for track in tracks:
            native_accuraterip_notes(job, f"Track {track.number:2d}", track, notes)
        native_summary(job, tracks, notes)
    return lines + ["", "End of status report"]
