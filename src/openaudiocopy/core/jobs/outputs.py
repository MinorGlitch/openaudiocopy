"""Project validated outputs onto extraction results without changing read results."""

from dataclasses import replace
from pathlib import Path

from openaudiocopy.core.planning.output_paths import (
    encoded_destination,
    output_destinations,
)
from openaudiocopy.core.planning.plan import ExtractionPlan
from openaudiocopy.encoding.model import EncodingSnapshot, EncodingStatus

from .model import (
    EncodingOutcome,
    JobResult,
    OutputFileResult,
    PassStatus,
    TrackResult,
    TrackStatus,
)


def output_tracks(
    plan: ExtractionPlan,
    directory: Path,
    tracks: tuple[TrackResult, ...],
    outputs: tuple[OutputFileResult, ...],
) -> tuple[TrackResult, ...]:
    updated = list(tracks)
    for index, track in enumerate(plan.tracks):
        files = plan.output.files_for(track.source.number)
        destinations = tuple(
            path
            for file in files
            for path in output_destinations(
                directory,
                file.filename,
                plan.output_mode,
                plan.encodings,
                keep_wave=plan.keep_wave,
            )
        )
        written = {item.path: item for item in outputs if item.checked}
        if not destinations or any(path not in written for path in destinations):
            continue
        output = written[destinations[0]] if len(files) == 1 else None
        span = next(s for s in files[0].spans if s.track_number == track.source.number)
        updated[index] = replace(
            updated[index],
            status=TrackStatus.WRITTEN,
            output=output.path if output is not None else None,
            output_checked=True,
            file_range=(
                output.processing.trim.map_range(span.file_range)
                if output.processing is not None
                else span.file_range
            )
            if output is not None
            else None,
        )

    return tuple(updated)


def encoded_outputs(
    snapshots: tuple[EncodingSnapshot, ...],
) -> tuple[tuple[OutputFileResult, ...], tuple[EncodingOutcome, ...], tuple[str, ...]]:
    outputs = []
    outcomes = []
    failures = []
    for item in snapshots:
        request = item.request
        outcomes.append(
            EncodingOutcome(
                path=request.destination,
                preset=request.preset.name,
                codec=request.preset.codec,
                status=item.status.value,
                error=item.error,
                version=request.identity.version,
                executable_sha256=request.identity.sha256,
                attempts=item.attempts,
                validation=item.validation,
            )
        )
        if item.error:
            failures.append(item.error)
        if item.status != EncodingStatus.COMPLETE:
            failures.append(item.error or item.status.value)
            continue
        outputs.append(
            OutputFileResult(
                path=request.destination,
                source_filename=request.source_filename,
                digest=request.source.digest,
                processing=request.source.processing,
                track_numbers=request.track_numbers,
                preset=request.preset.identifier,
                encoder_version=request.identity.version,
                encoder_sha256=request.identity.sha256,
                validation=item.validation,
            )
        )
    return tuple(outputs), tuple(outcomes), tuple(dict.fromkeys(failures))


def encoding_ready(plan: ExtractionPlan, result: JobResult) -> bool:
    """All reads and planned encoder submissions exist; only finishing is needed."""
    if not result.encoding_tasks or result.directory is None or not plan.encodings:
        return False
    if result.failure is not None and result.failure.code not in (
        "encoding_failed",
        "encoder_unavailable",
    ):
        return False
    if plan.keep_wave:
        if not {
            result.directory / cue.filename for cue in plan.output.cue_sheets
        } <= set(result.cue_sheets):
            return False
        if plan.playlist.enabled:
            from openaudiocopy.encoding.planning import extraction_encoding
            from openaudiocopy.encoding.playlist import plan_playlist

            playlist = plan_playlist(extraction_encoding(plan), result.directory)
            if playlist.destination not in result.playlists:
                return False
    expected = {
        encoded_destination(
            result.directory, file.filename, plan.output_mode, preset, plan.encodings[0]
        )
        for file in plan.output.files
        for preset in plan.encodings
    }
    return expected == {item.path for item in result.encodings} and all(
        (read := track.pass_result(kind)) is not None
        and read.status == PassStatus.COMPLETE
        for track in result.tracks
        for kind in plan.operation.passes
    )
