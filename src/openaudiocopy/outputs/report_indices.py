"""EAC's index report: one block per index file, without names, gaps or CRCs."""

from openaudiocopy.core.jobs.model import FilePassResult, JobResult
from openaudiocopy.core.models.encoding import OutputPreset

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
from .report_items import (
    Item,
    item_aborted,
    length_lines,
    measured_lines,
    native_item_notes,
    position_findings,
    write_error_lines,
)
from .report_native import NativeNotes


def _index_block(
    job: JobResult,
    item: Item,
    preset: OutputPreset | None,
    tally: ReportTally,
    notes: NativeNotes,
) -> list[str]:
    lines = [item.heading, ""]
    if job.details is not None:
        data_boundary_notes(
            job.details.layout,
            item.files[0].spans,
            item.heading,
            notes,
            with_sectors=True,
        )
    native_item_notes(job, item, preset, notes)

    positions = position_findings(job, item, tally)
    lines.extend(positions)
    if item_aborted(job, item, preset, tally):
        return lines + ["     Copy aborted"]

    errors, finished = length_lines(job, item, tally)
    lines.extend(errors)
    lines.extend(write_error_lines(job, item, preset, tally))
    lines.extend(measured_lines(job, item, "Track"))
    finished = finished or bool(positions)
    lines.append("     Copy finished" if finished else "     Copy OK")
    return lines


def index_report(
    job: JobResult,
    preset: OutputPreset | None,
    tally: ReportTally,
    notes: NativeNotes,
) -> list[str]:
    groups: dict[str, list[FilePassResult]] = {}
    for result in job.file_passes:
        groups.setdefault(result.file.filename, []).append(result)

    lines: list[str] = []
    for passes in groups.values():
        file = passes[0].file
        number = file.spans[0].track_number
        index = file.index_number if file.index_number is not None else 1
        heading = f"Track {number:2d}, Index {index:2d}"
        track = next(t for t in job.tracks if t.number == number)
        item = Item(heading, (file,), tuple(passes), (track,))
        if lines:
            lines.append("")
        lines.extend(_index_block(job, item, preset, tally, notes))

    lines.append("")
    outcomes = tuple(
        outcome
        for track in job.tracks
        if (outcome := track_outcome(job, track)) is not None
    )
    if accuraterip_active(job):
        if outcomes:
            lines += ["", "AccurateRip summary", ""]
            lines.extend(summary_track_line(outcome) for outcome in outcomes)
            lines += ["", *summary_lines(outcomes, errors=tally.errors), ""]
        for track in job.tracks:
            native_accuraterip_notes(job, f"Track {track.number:2d}", track, notes)
        native_summary(job, job.tracks, notes)
    tally.finish(job)
    return lines + [tally.summary_line(), "", "End of status report"]
