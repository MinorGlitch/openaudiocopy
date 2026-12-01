"""EAC's track result conventions with explicit native coverage and failures."""

from openaudiocopy.core.jobs.model import (
    JobResult,
    PassComparison,
    PassStatus,
    TrackResult,
    TrackStatus,
)
from openaudiocopy.core.models.operation import ExtractionOperation

from .report_accuraterip import report_pass, verification_lines
from .report_data_boundary import data_boundary_lines
from .report_files import file_paths, outputs_complete, partial_output_lines
from .report_header import pregap_time
from .report_metrics import measurement_lines
from .report_paths import ReportPaths
from .report_positions import suspicious_positions
from .report_processing import peak_lines, trim_lines


def track_lines(job: JobResult, track: TrackResult) -> list[str]:
    catalog = job.details is not None and job.details.catalog is not None
    lines = ["", f"Track {track.number:2d}", ""]
    file_passes = tuple(
        p
        for p in job.file_passes
        if any(s.track_number == track.number for s in p.file.spans)
    )
    paths = dict.fromkeys(
        path for result in file_passes for path in file_paths(job, result.file)
    )
    if not paths and track.output is not None:
        paths[track.output] = None
    report_paths = ReportPaths.for_job(job)
    lines.extend(f"     Filename {report_paths.file(path)}" for path in paths)
    if paths:
        lines.append("")
    if job.details is not None:
        source = next(t for t in job.details.layout.tracks if t.number == track.number)
        if source.pregap_known and (
            source.pregap_start != source.start
            or source.number == job.details.layout.tracks[0].number
        ):
            time = pregap_time(
                source.start - source.pregap_start,
                frames=job.details.report_frames,
            )
            lines.append(f"     Pre-gap length  {time}")
            lines.append("")

        spans = tuple(
            span
            for result in file_passes
            for span in result.file.spans
            if span.track_number == track.number
        )
        boundary = data_boundary_lines(
            job.details.layout, tuple(dict.fromkeys(spans)), with_sectors=True
        )
        if boundary:
            lines.extend(boundary)
            lines.append("")

    for read in track.passes:
        if read.status != PassStatus.COMPLETE:
            lines.append(f"     {read.kind.value} pass: {read.status.value}")
        if read.missing_ranges:
            lines.append(
                f"     {read.kind.value}: Unavailable audio was replaced with silence; "
                "source coverage is incomplete"
            )
        if read.recovery.suspicious_ranges and file_passes:
            lines.extend(
                f"     Suspicious position {position}"
                for position in suspicious_positions(
                    file_passes[0].file,
                    read.recovery.suspicious_ranges,
                    job.details.settings.read_offset_frames if job.details else 0,
                )
            )

    lines.extend(peak_lines(job, file_passes))
    lines.extend(measurement_lines(job, file_passes))
    for read in track.passes:
        if read.digest is not None and read.status == PassStatus.COMPLETE:
            rendered = next((p for p in file_passes if p.kind == read.kind), None)
            if rendered is not None and rendered.file.processing.trim_silence:
                if rendered.processing is not None:
                    lines.append(
                        f"     {read.kind.value} CRC "
                        f"{rendered.processing.retained_digest.crc32}"
                    )
                    lines.extend(trim_lines(rendered))
                lines.append(f"     Source {read.kind.value} CRC {read.digest.crc32}")
                if rendered.digest is not None:
                    lines.append(
                        f"     Output {read.kind.value} CRC {rendered.digest.crc32}"
                    )
            elif catalog:
                rendered = next(
                    (
                        p
                        for p in job.file_passes
                        if p.kind == read.kind
                        and any(s.track_number == track.number for s in p.file.spans)
                    ),
                    None,
                )
                if rendered is not None and rendered.processing is not None:
                    lines.append(
                        f"     {read.kind.value} CRC "
                        f"{rendered.processing.retained_digest.crc32}"
                    )
                lines.append(f"     Source {read.kind.value} CRC {read.digest.crc32}")
                if rendered is not None and rendered.digest is not None:
                    lines.append(
                        f"     Output {read.kind.value} CRC {rendered.digest.crc32}"
                    )
            else:
                lines.append(f"     {read.kind.value} CRC {read.digest.crc32}")
                if job.details is not None and job.details.normalization.enabled:
                    rendered = next(
                        (p for p in file_passes if p.kind == read.kind), None
                    )
                    if rendered is not None and rendered.digest is not None:
                        lines.append(
                            f"     Output {read.kind.value} CRC {rendered.digest.crc32}"
                        )

    read = report_pass(job, track)
    if read is not None and not catalog:
        if job.details is not None and (
            job.details.normalization.enabled or job.details.trim_silence
        ):
            lines.append("     Source audio verification:")
        lines.extend(verification_lines(read.accuraterip))

    if track.comparison == PassComparison.MISMATCH:
        lines.append("     Test and copy results do not match")
    files = {result.file.filename: result.file for result in file_passes}
    for file in files.values():
        lines.extend(partial_output_lines(job, file))
    suspicious = any(item.recovery.suspicious_ranges for item in track.passes)
    # As in EAC, audio delivered with suspicious positions is finished, not OK.
    outcome = "finished" if suspicious else "OK"
    if (
        track.status == TrackStatus.WRITTEN
        and track.output_checked
        and all(outputs_complete(job, file) for file in files.values())
    ):
        lines.append(f"     Copy {outcome}")
    elif (
        job.operation == ExtractionOperation.TEST
        and read is not None
        and read.status == PassStatus.COMPLETE
        and file_passes
        and all(
            p.status == PassStatus.COMPLETE and p.digest is not None
            for p in file_passes
        )
    ):
        lines.append(f"     Test {outcome}")
    else:
        lines.append(
            "     Copy aborted" if job.operation.writes_audio else "     Test aborted"
        )
    return lines
