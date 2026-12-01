"""EAC's index sections use one summary per file, without ordinary CRC lines."""

from openaudiocopy.core.jobs.model import FilePassResult, JobResult, PassStatus
from openaudiocopy.core.models.operation import ReadPass

from .report_data_boundary import data_boundary_lines
from .report_files import outputs_complete, partial_output_lines, selected_pass
from .report_metrics import measurement_lines
from .report_positions import suspicious_positions
from .report_processing import peak_lines, trim_lines


def index_lines(job: JobResult) -> list[str]:
    groups: dict[str, list[FilePassResult]] = {}
    for result in job.file_passes:
        groups.setdefault(result.file.filename, []).append(result)
    correction = job.details.settings.read_offset_frames if job.details else 0
    lines = []
    for passes in groups.values():
        file = passes[0].file
        result = selected_pass(job, tuple(passes))
        number = file.spans[0].track_number
        lines += ["", f"Track {number:2d}, Index {file.index_number:2d}", ""]
        track = next(t for t in job.tracks if t.number == number)
        if job.details is not None:
            boundary = data_boundary_lines(
                job.details.layout, file.spans, with_sectors=True
            )
            if boundary:
                lines.extend(boundary)
                lines.append("")
        suspicious = False
        for previous in passes:
            read = track.pass_result(previous.kind)
            if read is None:
                continue
            if any(
                missing.start < span.source.end and span.source.start < missing.end
                for missing in read.missing_ranges
                for span in file.spans
            ):
                lines.append("     Unavailable audio was replaced with silence")
            positions = suspicious_positions(
                file, read.recovery.suspicious_ranges, correction
            )
            suspicious = suspicious or bool(positions)
            lines.extend(
                f"     Suspicious position {position}" for position in positions
            )
            if previous.status != PassStatus.COMPLETE:
                lines.append(
                    f"     {previous.kind.value} pass: {previous.status.value}"
                )

        lines.extend(peak_lines(job, tuple(passes)))
        lines.extend(measurement_lines(job, tuple(passes)))
        if result is not None:
            lines.extend(trim_lines(result))
        lines.extend(partial_output_lines(job, file))
        outcome = "finished" if suspicious else "OK"
        if result is not None and result.status == PassStatus.COMPLETE:
            if result.kind == ReadPass.COPY and outputs_complete(job, file):
                lines.append(f"     Copy {outcome}")
                continue
            if result.kind == ReadPass.TEST:
                lines.append(f"     Test {outcome}")
                continue
            lines.append("     Output was not published")
        lines.append(
            "     Copy aborted" if job.operation.writes_audio else "     Test aborted"
        )
    return lines
