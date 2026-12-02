"""EAC's ordinary track report: one block per track, then the summaries."""

from openaudiocopy.core.jobs.model import JobResult, PassStatus, TrackResult
from openaudiocopy.core.models.encoding import OutputPreset
from openaudiocopy.core.models.operation import ReadPass
from openaudiocopy.core.models.output import AudioFile
from openaudiocopy.core.models.units import FRAMES_PER_SECTOR
from openaudiocopy.core.pcm.checksums import PcmDigest

from .report_accuraterip import (
    AccurateRipOutcome,
    accuraterip_active,
    accuraterip_line,
    native_accuraterip_notes,
    native_summary,
    summary_lines,
    track_outcome,
)
from .report_data_boundary import data_boundary_lines
from .report_errors import ReportTally
from .report_files import output_path
from .report_header import gaps_detected, pregap_time
from .report_items import (
    Item,
    crc_lines,
    item_aborted,
    length_lines,
    measured_lines,
    native_item_notes,
    position_findings,
    write_error_lines,
)
from .report_native import NativeNotes
from .report_paths import ReportPaths

# Every disc's program area begins two seconds after the lead-in. EAC counts
# them in the first track's pre-gap.
LEAD_IN_PREGAP_SECTORS = 150


def _track_item(job: JobResult, track: TrackResult) -> Item:
    passes = tuple(
        result
        for result in job.file_passes
        if any(span.track_number == track.number for span in result.file.spans)
    )
    files = tuple(dict.fromkeys(result.file for result in passes))
    return Item(f"Track {track.number:2d}", files, passes, (track,))


def _main_file(job: JobResult, track: TrackResult, item: Item) -> AudioFile | None:
    """The file holding the track's INDEX 01, which EAC names in the block."""
    if not item.files:
        return None
    if job.details is None:
        return item.files[0]
    source = next(t for t in job.details.layout.tracks if t.number == track.number)
    start = source.start * FRAMES_PER_SECTOR
    return next(
        (
            file
            for file in item.files
            for span in file.spans
            if span.track_number == track.number
            and span.source.start <= start < span.source.end
        ),
        item.files[0],
    )


def _pregap_lines(job: JobResult, track: TrackResult) -> list[str]:
    details = job.details
    if details is None or not gaps_detected(details.layout):
        return []
    source = next(t for t in details.layout.tracks if t.number == track.number)
    sectors = source.start - source.pregap_start
    if source == details.layout.tracks[0]:
        sectors += LEAD_IN_PREGAP_SECTORS
    elif not sectors:
        return []
    time = pregap_time(sectors, frames=details.report_frames)
    return [f"     Pre-gap length {time}", ""]


def _track_digest(
    job: JobResult, track: TrackResult, item: Item, kind: ReadPass
) -> PcmDigest | None:
    read = track.pass_result(kind)
    if read is None or read.status != PassStatus.COMPLETE:
        return None
    rendered = next((p for p in item.passes if p.kind == kind), None)
    catalog = job.details is not None and job.details.catalog is not None
    if (
        rendered is not None
        and rendered.processing is not None
        and (rendered.file.processing.trim_silence or catalog)
    ):
        return rendered.processing.retained_digest
    return read.digest


def _track_block(
    job: JobResult,
    track: TrackResult,
    preset: OutputPreset | None,
    tally: ReportTally,
    notes: NativeNotes,
) -> tuple[list[str], AccurateRipOutcome | None]:
    item = _track_item(job, track)
    paths = ReportPaths.for_job(job)
    lines = [item.heading, ""]
    main = _main_file(job, track, item)
    if main is not None:
        filename = paths.file(output_path(job, main, preset))
        lines += [f"     Filename {filename}", ""]
    lines.extend(_pregap_lines(job, track))

    if job.details is not None:
        spans = tuple(
            span
            for file in item.files
            for span in file.spans
            if span.track_number == track.number
        )
        for line in data_boundary_lines(job.details.layout, spans, with_sectors=True):
            notes.item(item.heading, line.strip())
    native_item_notes(job, item, preset, notes)
    native_accuraterip_notes(job, item.heading, track, notes)

    positions = position_findings(job, item, tally)
    lines.extend(positions)
    outcome = track_outcome(job, track)
    if item_aborted(job, item, preset, tally):
        lines.append("     Copy aborted")
        return lines, outcome

    errors, finished = length_lines(job, item, tally)
    lines.extend(errors)
    lines.extend(write_error_lines(job, item, preset, tally))
    lines.extend(measured_lines(job, item, "Track"))
    lines.extend(
        crc_lines(job, item, lambda kind: _track_digest(job, track, item, kind))
    )
    catalog = job.details is not None and job.details.catalog is not None
    if outcome is not None and not catalog and accuraterip_active(job):
        lines.append(accuraterip_line(outcome))
    finished = finished or bool(positions)
    lines.append("     Copy finished" if finished else "     Copy OK")
    return lines, outcome


def track_report(
    job: JobResult,
    preset: OutputPreset | None,
    tally: ReportTally,
    notes: NativeNotes,
) -> list[str]:
    lines: list[str] = []
    outcomes = []
    for track in job.tracks:
        if lines:
            lines.append("")
        block, outcome = _track_block(job, track, preset, tally, notes)
        lines.extend(block)
        if outcome is not None:
            outcomes.append(outcome)

    lines.append("")
    catalog = job.details is not None and job.details.catalog is not None
    if not catalog and accuraterip_active(job):
        if outcomes:
            lines += ["", *summary_lines(tuple(outcomes), errors=tally.errors), ""]
        native_summary(job, job.tracks, notes)
    tally.finish(job)
    return lines + [tally.summary_line(), "", "End of status report"]
