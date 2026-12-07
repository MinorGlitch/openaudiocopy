"""Extraction logs in EAC 1.8's format, derived entirely from immutable results.

Normal logs identify OpenAudioCopy and add its own section for facts EAC's
log has no line for. EAC compatibility mode writes EAC's title and heading and
leaves that section out; the manifest records every fact in both modes.
"""

from openaudiocopy.core.jobs.model import JobResult
from openaudiocopy.core.models.encoding import OutputPreset
from openaudiocopy.core.models.output import OutputMode

from .log_checksum import append_checksum
from .logfile import save_report as save_report
from .report_ctdb import ctdb_lines, native_ctdb_notes
from .report_errors import ReportTally
from .report_files import album_log_output
from .report_header import header_lines
from .report_indices import index_report
from .report_native import NativeNotes, closing_notes
from .report_pass import track_report
from .report_paths import ReportPaths
from .report_range import range_report


def result_text(job: JobResult) -> str:
    """The album log's first report: the first output preset's, or the WAV files'.

    Kept WAV files belong to that report, as in EAC; they have no log of their
    own.
    """
    return preset_report_text(job, album_log_output(job.details))


def preset_report_text(job: JobResult, preset: OutputPreset | None) -> str:
    """The log of one output set; only its Filename and output lines differ."""
    notes = NativeNotes()
    tally = ReportTally(job)
    lines = header_lines(job, preset, notes)
    mode = job.details.output_mode if job.details else OutputMode.TRACKS
    if mode in (OutputMode.IMAGE, OutputMode.RANGE):
        lines.extend(range_report(job, preset, tally, notes))
    elif mode == OutputMode.INDICES:
        lines.extend(index_report(job, preset, tally, notes))
    else:
        lines.extend(track_report(job, preset, tally, notes))

    paths = ReportPaths.for_job(job)
    compatible = job.details is not None and job.details.eac_log_compatibility
    if job.details is None or job.details.catalog is None:
        lines.extend(
            ctdb_lines(
                job.ctdb,
                compatible=compatible,
                paths=paths,
                submission=job.ctdb_submission,
            )
        )
        native_ctdb_notes(job.ctdb, paths, notes, job.ctdb_submission)
    closing_notes(job, notes)
    if not compatible:
        lines.extend(notes.section())

    text = "\n".join(lines) + "\n"
    if job.details is None or job.details.report_checksum:
        text = append_checksum(text)
    return text
