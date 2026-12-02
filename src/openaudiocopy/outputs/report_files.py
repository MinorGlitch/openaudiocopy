"""Select the files one log describes and the pass used for its human summary."""

from pathlib import Path

from openaudiocopy.core.jobs.model import (
    FilePassResult,
    JobResult,
    OutputFileResult,
    RunDetails,
)
from openaudiocopy.core.models.encoding import OutputPreset
from openaudiocopy.core.models.operation import ExtractionOperation, ReadPass
from openaudiocopy.core.models.output import AudioFile
from openaudiocopy.core.planning.output_paths import (
    OutputSet,
    base_directory,
    primary_set,
)


def album_log_output(details: RunDetails | None) -> OutputPreset | None:
    """The primary output set the album log reports on first: a preset or WAV."""
    if details is None or not details.presets:
        return None
    return details.presets[0]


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


def output_path(job: JobResult, file: AudioFile, preset: OutputPreset | None) -> Path:
    """Filename names the requested output, even when publication failed."""
    identifier = preset.identifier if preset is not None else None
    published = next(
        (item.path for item in file_outputs(job, file) if item.preset == identifier),
        None,
    )
    if published is not None:
        return published

    output = OutputSet(preset)
    if job.directory is None:
        return Path(output.filename(file.filename))
    sets = job.details.output_sets if job.details is not None else ()
    planned = next((item for item in sets if item.preset == preset), None)
    if planned is None:
        return output.destination(job.directory, file.filename)
    root = base_directory(job.directory, primary_set(sets).folder)
    return planned.destination(root, file.filename)


def output_checked(
    job: JobResult, file: AudioFile, preset: OutputPreset | None
) -> bool:
    path = output_path(job, file, preset)
    return any(item.path == path and item.checked for item in file_outputs(job, file))


def output_failed(job: JobResult, file: AudioFile, preset: OutputPreset | None) -> bool:
    path = output_path(job, file, preset)
    return any(error.path == path for error in job.output_errors)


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
