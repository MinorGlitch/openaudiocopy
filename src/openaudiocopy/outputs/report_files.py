"""Select a file's published outputs and the pass used for its human summary."""

from pathlib import Path

from openaudiocopy.core.jobs.model import FilePassResult, JobResult, OutputFileResult
from openaudiocopy.core.models.operation import ExtractionOperation, ReadPass
from openaudiocopy.core.models.output import AudioFile, OutputMode
from openaudiocopy.core.planning.output_paths import output_destinations

from .report_paths import ReportPaths


def file_outputs(job: JobResult, file: AudioFile) -> tuple[OutputFileResult, ...]:
    return tuple(
        output
        for output in job.outputs
        if output.source_filename == file.filename
        or (
            output.source_filename is None
            and output.path.stem == Path(file.filename).stem
            and output.track_numbers == tuple(s.track_number for s in file.spans)
        )
    )


def selected_pass(
    job: JobResult, passes: tuple[FilePassResult, ...]
) -> FilePassResult | None:
    kind = ReadPass.TEST if job.operation == ExtractionOperation.TEST else ReadPass.COPY
    return next((result for result in passes if result.kind == kind), None)


def file_paths(job: JobResult, file: AudioFile) -> tuple[Path, ...]:
    """Filename identifies the requested output, even when publication failed."""
    paths = dict.fromkeys(output.path for output in file_outputs(job, file))
    if job.directory is None:
        return tuple(paths)

    details = job.details
    for path in output_destinations(
        job.directory,
        file.filename,
        details.output_mode if details else OutputMode.TRACKS,
        details.presets if details else (),
        keep_wave=details.keep_wave if details else False,
    ):
        paths[path] = None
    return tuple(paths)


def outputs_complete(job: JobResult, file: AudioFile) -> bool:
    expected = file_paths(job, file)
    checked = {item.path for item in file_outputs(job, file) if item.checked}
    return bool(expected) and all(path in checked for path in expected)


def partial_output_lines(job: JobResult, file: AudioFile) -> list[str]:
    """Identify the missing members of a partially published output set."""
    if not job.operation.writes_audio or not file_outputs(job, file):
        return []
    checked = {item.path for item in file_outputs(job, file) if item.checked}
    report_paths = ReportPaths.for_job(job)
    return [
        f"     Output not published: {report_paths.file(path)}"
        for path in file_paths(job, file)
        if path not in checked
    ]


def incomplete_source(job: JobResult, result: FilePassResult) -> bool:
    for span in result.file.spans:
        track = next((t for t in job.tracks if t.number == span.track_number), None)
        read = track.pass_result(result.kind) if track is not None else None
        if read is None:
            return True

        if any(
            missing.start < span.source.end and span.source.start < missing.end
            for missing in read.missing_ranges
        ):
            return True

    return False
