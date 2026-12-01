"""EAC-style range reports use file-wide reads, with separate track verification."""

from openaudiocopy.core.jobs.model import (
    FilePassResult,
    JobResult,
    PassStatus,
    TrackStatus,
)
from openaudiocopy.core.models.operation import ExtractionOperation

from .report_data_boundary import data_boundary_lines
from .report_files import file_paths, outputs_complete, partial_output_lines
from .report_metrics import measurement_lines
from .report_paths import ReportPaths
from .report_positions import suspicious_positions
from .report_processing import peak_lines, trim_lines


def _range_lines(job: JobResult, passes: tuple[FilePassResult, ...]) -> list[str]:
    file = passes[0].file
    numbers = tuple(span.track_number for span in file.spans)
    tracks = tuple(track for track in job.tracks if track.number in numbers)
    lines = [
        "",
        "Selected range",
        "",
        f"     Sectors {file.spans[0].source.start // 588} - "
        f"{(file.spans[-1].source.end - 1) // 588}",
    ]
    if job.details is not None:
        lines.extend(
            data_boundary_lines(job.details.layout, file.spans, with_sectors=False)
        )
    paths = file_paths(job, file)
    report_paths = ReportPaths.for_job(job)
    lines.extend(f"     Filename {report_paths.file(path)}" for path in paths)
    if paths:
        lines.append("")

    for result in passes:
        for track in tracks:
            read = track.pass_result(result.kind)
            if read is None:
                continue
            if read.missing_ranges:
                lines.append(
                    f"     Track {track.number:02d} {read.kind.value}: "
                    "Unavailable audio was replaced with silence; "
                    "source coverage is incomplete"
                )
            lines.extend(
                f"     Suspicious position {position}"
                for position in suspicious_positions(
                    file,
                    read.recovery.suspicious_ranges,
                    job.details.settings.read_offset_frames if job.details else 0,
                )
            )

    lines.extend(peak_lines(job, passes))
    lines.extend(measurement_lines(job, passes))
    for result in passes:
        if result.status == PassStatus.COMPLETE and result.digest is not None:
            digest = result.source_digest or result.digest
            if result.file.processing.trim_silence and result.processing is not None:
                digest = result.processing.retained_digest
                lines.extend(trim_lines(result))
                if result.source_digest is not None:
                    lines.append(
                        f"     Source {result.kind.value} CRC "
                        f"{result.source_digest.crc32}"
                    )
            lines.append(f"     {result.kind.value} CRC {digest.crc32}")
            if result.file.processing.active:
                lines.append(
                    f"     Output {result.kind.value} CRC {result.digest.crc32}"
                )
        else:
            lines.append(f"     {result.kind.value} pass: {result.status.value}")

    lines.extend(partial_output_lines(job, file))
    suspicious = any(
        read.recovery.suspicious_ranges for track in tracks for read in track.passes
    )
    outcome = "finished" if suspicious else "OK"
    if outputs_complete(job, file) and all(
        track.status == TrackStatus.WRITTEN for track in tracks
    ):
        lines.append(f"     Copy {outcome}")
    elif job.operation == ExtractionOperation.TEST and all(
        p.status == PassStatus.COMPLETE for p in passes
    ):
        lines.append(f"     Test {outcome}")
    else:
        lines.append(
            "     Test aborted"
            if not job.operation.writes_audio
            else "     Copy aborted"
        )
    return lines


def range_lines(job: JobResult) -> list[str]:
    lines = ["", "Range status and errors"]
    groups: dict[str, list[FilePassResult]] = {}
    for result in job.file_passes:
        groups.setdefault(result.file.filename, []).append(result)
    for passes in groups.values():
        lines.extend(_range_lines(job, tuple(passes)))

    return lines
