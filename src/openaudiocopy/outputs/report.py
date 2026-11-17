"""Readable native logs derived entirely from immutable engine results."""

from dataclasses import replace

from openaudiocopy.core.jobs.model import (
    JobPhase,
    JobResult,
)
from openaudiocopy.core.models.codec import ValidationKind
from openaudiocopy.core.models.output import OutputMode

from .log_checksum import append_checksum
from .logfile import save_report as save_report
from .report_accuraterip import accuraterip_summary
from .report_ctdb import ctdb_lines
from .report_errors import failure_label, has_errors
from .report_header import header_lines
from .report_indices import index_lines
from .report_pass import track_lines
from .report_paths import ReportPaths
from .report_range import range_lines
from .report_recovery import recovery_text


def result_text(result: JobResult) -> str:
    """EAC-style extraction report, with OpenAudioCopy identified as its writer."""
    if result.before_database_recovery is not None:
        reports = [result_text(result.before_database_recovery)]
        for record in result.database_recovery:
            text = recovery_text(record, ReportPaths.for_job(result))
            if result.details is None or result.details.report_checksum:
                text = append_checksum(text)
            reports.append(text)
        return "\n".join(reports)
    if result.earlier_attempts:
        reports = [result_text(attempt) for attempt in result.earlier_attempts]
        reports.append(result_text(replace(result, earlier_attempts=())))
        return "\n".join(reports)
    paths = ReportPaths.for_job(result)
    lines = header_lines(result)
    mode = result.details.output_mode if result.details else OutputMode.TRACKS
    is_range = mode in (OutputMode.IMAGE, OutputMode.RANGE)
    if is_range:
        lines.extend(range_lines(result))
    elif mode == OutputMode.INDICES:
        lines.extend(index_lines(result))
    else:
        for track in result.tracks:
            lines.extend(track_lines(result, track))

    if not is_range:
        lines.extend(
            accuraterip_summary(result, include_tracks=mode == OutputMode.INDICES)
        )

    lines.append("")
    if has_errors(result):
        lines.append("There were errors")
    elif result.phase == JobPhase.COMPLETED:
        lines.append("No errors occurred")
    if result.failure is not None:
        lines += [
            "",
            failure_label(result.failure.code),
            paths.diagnostic(result.failure.message),
        ]
    elif result.phase == JobPhase.CANCELLED:
        lines.append("Extraction cancelled")
    lines.extend(f"Warning: {paths.diagnostic(warning)}" for warning in result.warnings)
    for track in result.tracks:
        for read in track.passes:
            if read.recovery.conflicting_read_ranges:
                lines.append(
                    f"Warning: Track {track.number:02d} {read.kind.value}: "
                    "Recovery selected between conflicting drive values. "
                    "Read agreement alone does not establish accuracy; "
                    "see AccurateRip/CTDB verification."
                )
            if read.recovery.conflicting_order_ranges:
                lines.append(
                    f"Warning: Track {track.number:02d} {read.kind.value}: "
                    "Drive reads gave conflicting sample-order evidence. "
                    "Read agreement alone does not establish accuracy; "
                    "see AccurateRip/CTDB verification."
                )
    lines.extend(
        f"Retained source audio for encoding retry: {paths.file(path)}"
        for path in result.retained_audio
    )
    if any(
        output.validation is not None and output.validation.deemphasis_applied
        for output in result.outputs
    ):
        lines.extend(
            [
                "De-emphasis applied to corrected output copies (50/15 microseconds).",
                "Test/Copy CRCs and database verification describe the original audio.",
                "",
            ]
        )
    if any(
        read.recovery.reused_frames for track in result.tracks for read in track.passes
    ):
        lines.append(
            "Recovery retry used previously accepted audio from this extraction."
        )
    if is_range:
        lines.extend(accuraterip_summary(result))
    if any(
        output.validation is not None
        and output.validation.kind == ValidationKind.LOSSY_AUDIO
        for output in result.outputs
    ):
        lines += [
            "",
            "Lossy output: Test/Copy CRCs and database verification describe "
            "the source audio before encoding.",
        ]
    lines += ["", "End of status report"]
    if result.details is None or result.details.catalog is None:
        lines.extend(ctdb_lines(result.ctdb, paths=paths))
    text = "\n".join(lines) + "\n"
    if result.details is None or result.details.report_checksum:
        text = append_checksum(text)
    return text
