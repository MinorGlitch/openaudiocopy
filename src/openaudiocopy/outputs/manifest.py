"""Explicit extraction reports; queue bookkeeping stays in the private database."""

import hashlib
import json
from dataclasses import asdict
from typing import Any

from openaudiocopy.core.analysis.disc_turns import skipped_turns
from openaudiocopy.core.jobs.model import JobResult, PassResult, RunDetails, TrackResult
from openaudiocopy.core.models.checksums import ChecksumResult
from openaudiocopy.core.models.encoding import AudioTags, OutputPreset
from openaudiocopy.core.models.output import AudioFile
from openaudiocopy.core.models.recovery import NO_RECOVERY
from openaudiocopy.core.models.units import SampleRange
from openaudiocopy.core.planning.output_paths import WAVE_OUTPUT, OutputSet
from openaudiocopy.core.planning.plan import ExtractionPlan
from openaudiocopy.persistence.documents import (
    document_header,
    report_header,
    require_document,
)

from .report_files import album_log_output
from .report_paths import ReportPaths
from .report_positions import file_positions, sector_bounds
from .verification import accuraterip_document, ctdb_document


def tags_document(tags: AudioTags) -> dict[str, Any]:
    return {
        "values": tags.values,
        "pictures": [
            {
                "bytes": len(picture.data),
                "sha256": hashlib.sha256(picture.data).hexdigest(),
                "role": picture.role,
                "description": picture.description,
            }
            for picture in tags.pictures
        ],
    }


def preset_document(preset: OutputPreset) -> dict[str, Any]:
    return {
        "name": preset.name,
        "codec": preset.codec,
        "settings": asdict(preset.settings),
        "write_tags": preset.write_tags,
        "embed_cover": preset.embed_cover,
        "replay_gain": preset.replay_gain,
        "deemphasis": preset.deemphasis,
        "folder": preset.folder,
    }


def _run_details(details: RunDetails) -> dict[str, Any]:
    # Each run is self-contained. Historical configuration never depends on
    # merging changes into the latest plan.
    document: dict[str, Any] = {
        "writer_version": details.version,
        "started_at": details.started_at,
        "completed_at": details.finished_at,
        "drive": asdict(details.drive),
        "layout": asdict(details.layout),
        "settings": asdict(details.settings),
        "output_mode": details.output_mode,
        "album": asdict(details.album),
        "keep_wave": details.keep_wave,
        "normalization": asdict(details.normalization),
        "trim_silence": details.trim_silence,
    }
    if details.presets:
        document["encodings"] = [preset_document(preset) for preset in details.presets]
    if details.catalog is not None:
        document["catalog"] = asdict(details.catalog)
    if details.output_sets:
        document["output_sets"] = output_set_documents(details.output_sets)
    if details.encoder_configurations:
        document["encoder_configurations"] = [
            asdict(encoder) for encoder in details.encoder_configurations
        ]
    return document


def _checksum_documents(checksums: tuple[ChecksumResult, ...]) -> list[dict[str, Any]]:
    groups: dict[tuple[object, ...], dict[str, Any]] = {}
    for checksum in checksums:
        key = (
            checksum.track_number,
            checksum.purpose,
            checksum.origin,
            checksum.run_id,
            checksum.coverage,
            checksum.presence,
            checksum.definition.zero_samples,
            checksum.definition.pcm_format,
        )
        if key not in groups:
            groups[key] = {
                "track_number": checksum.track_number,
                "purpose": checksum.purpose,
                "origin": checksum.origin,
                "run_id": checksum.run_id,
                "coverage": asdict(checksum.coverage)
                if checksum.coverage is not None
                else None,
                "presence": checksum.presence,
                "zero_samples": checksum.definition.zero_samples,
                "pcm_format": checksum.definition.pcm_format,
                "values": [],
            }
        groups[key]["values"].append(
            {"algorithm": checksum.definition.algorithm, "value": checksum.value}
        )
    return list(groups.values())


def _pass_document(reading: PassResult) -> dict[str, Any]:
    document: dict[str, Any] = {
        "kind": reading.kind,
        "status": reading.status,
        "digest": asdict(reading.digest) if reading.digest is not None else None,
        "checksums": _checksum_documents(reading.checksums),
        "independent": reading.independent,
        "duration_seconds": reading.duration_seconds,
        "read_commands": reading.read_commands,
        "nonfresh_commands": reading.nonfresh_commands,
        "source_peak": reading.source_peak,
        "accuraterip": accuraterip_document(reading.accuraterip),
        "missing_ranges": [asdict(region) for region in reading.missing_ranges],
        "omitted_ranges": [asdict(region) for region in reading.omitted_ranges],
        "position_failures": [asdict(region) for region in reading.position_failures],
        "length_error": reading.length_error,
    }
    if reading.recovery != NO_RECOVERY:
        document["recovery"] = asdict(reading.recovery)

    skipped = skipped_turns(reading.recovery)
    if skipped:
        document["skipped_turns"] = [asdict(block) for block in skipped]
    if reading.edges:
        document["edges"] = [asdict(edge) for edge in reading.edges]
    return document


def _difference_document(
    region: SampleRange, files: tuple[AudioFile, ...], correction: int
) -> dict[str, Any]:
    """Source frames whose Test and Copy differ, their sectors and file positions."""
    first, last = sector_bounds(region)
    return {
        "start": region.start,
        "end": region.end,
        "first_sector": first,
        "last_sector": last,
        "files": [
            {"filename": file.filename, "second": second}
            for file, second in file_positions(files, region, correction)
        ],
    }


def _track_document(
    track: TrackResult, files: tuple[AudioFile, ...], correction: int
) -> dict[str, Any]:
    return {
        "number": track.number,
        "title": track.title,
        "status": track.status,
        "output": track.output,
        "output_checked": track.output_checked,
        "file_range": asdict(track.file_range)
        if track.file_range is not None
        else None,
        "passes": [_pass_document(reading) for reading in track.passes],
        "comparison": track.comparison,
        "test_copy_differences": [
            _difference_document(region, files, correction)
            for region in track.test_copy_differences
        ],
    }


def output_set_documents(sets: tuple[OutputSet, ...]) -> list[dict[str, Any]]:
    """Each output set and its folder, relative to the chosen output folder."""
    return [
        {"output": item.identifier, "folder": "/".join(item.folder)} for item in sets
    ]


def _log_documents(result: JobResult) -> list[dict[str, Any]]:
    """Each report and the log that holds it, in the order of the log's reports.

    A log can hold several reports: the album log reports on the primary
    output set, then on every preset whose files share its folder.
    """
    logs = []
    if result.log_path is not None:
        primary = album_log_output(result.details)
        output = primary.identifier if primary is not None else WAVE_OUTPUT
        logs.append({"path": result.log_path, "output": output})
    logs.extend({"path": log.path, "output": log.preset} for log in result.preset_logs)
    return logs


def _result_document(result: JobResult) -> dict[str, Any]:
    correction = 0
    if result.details is not None:
        correction = result.details.settings.read_offset_frames
    files = {item.file.filename: item.file for item in result.file_passes}

    document: dict[str, Any] = {
        "job_id": result.job_id,
        "phase": result.phase,
        "operation": result.operation,
        "virtual_source": result.virtual_source,
        "offset_description": result.offset_description,
        "details": _run_details(result.details) if result.details is not None else None,
        "tracks": [
            _track_document(track, tuple(files.values()), correction)
            for track in result.tracks
        ],
        "file_passes": [
            {
                "file": asdict(reading.file),
                "kind": reading.kind,
                "status": reading.status,
                "digest": asdict(reading.digest)
                if reading.digest is not None
                else None,
                "source_digest": asdict(reading.source_digest)
                if reading.source_digest is not None
                else None,
                "processing": asdict(reading.processing)
                if reading.processing is not None
                else None,
                "measurements": asdict(reading.measurements),
            }
            for reading in result.file_passes
        ],
        "outputs": [asdict(output) for output in result.outputs],
        "ctdb": [ctdb_document(check) for check in result.ctdb],
        "ctdb_submission": None
        if result.ctdb_submission is None
        else {
            "state": result.ctdb_submission.state.value,
            "message": result.ctdb_submission.message,
        },
        "drive_control": asdict(result.drive_control),
    }
    if result.failure is not None:
        document["failure"] = asdict(result.failure)
    for name, values in (
        ("cue_sheets", result.cue_sheets),
        ("playlists", result.playlists),
        ("warnings", result.warnings),
    ):
        if values:
            document[name] = values
    if result.encodings:
        document["encodings"] = [asdict(encoding) for encoding in result.encodings]
    if result.output_errors:
        document["output_errors"] = [asdict(error) for error in result.output_errors]
    logs = _log_documents(result)
    if logs:
        document["logs"] = logs
    if result.unappendable_logs:
        # An existing log under the usual name was not UTF-16 text, so a
        # numbered log was written beside it and the file left unchanged.
        document["unappendable_logs"] = result.unappendable_logs
    if result.repair_audio is not None:
        document["repair_audio"] = asdict(result.repair_audio)
    return document


def manifest_document(
    plan: ExtractionPlan, result: JobResult | None
) -> dict[str, object]:
    planned: dict[str, Any] = {
        "job_id": plan.job_id,
        "operation": plan.operation,
        "drive": asdict(plan.drive),
        "layout": asdict(plan.layout),
        "settings": asdict(plan.settings),
        "tracks": [
            {
                "number": track.source.number,
                "title": track.title,
                "audio": asdict(track.audio),
                "performer": track.performer,
                "composer": track.composer,
                "tags": track.tags,
            }
            for track in plan.tracks
        ],
        "output": asdict(plan.output),
        "album": asdict(plan.album),
        "normalization": asdict(plan.normalization),
        "trim_silence": plan.effective_trim,
        "private_report_paths": plan.private_report_paths,
        "eac_log_compatibility": plan.eac_log_compatibility,
    }
    if plan.catalog is not None:
        planned["catalog"] = asdict(plan.catalog)
    if plan.tags.values or plan.tags.pictures:
        planned["tags"] = tags_document(plan.tags)
    if plan.encodings:
        planned["keep_wave"] = plan.keep_wave
        planned["encodings"] = [preset_document(preset) for preset in plan.encodings]
    if plan.operation.writes_audio:
        planned["output_sets"] = output_set_documents(plan.output_sets)
    document = {
        **report_header("extraction"),
        "plan": planned,
        "pcm": {"sample_rate": 44100, "channels": 2, "sample_format": "s16le"},
        "result": _result_document(result) if result is not None else None,
    }
    return ReportPaths(plan.output_directory, plan.private_report_paths).document(
        document
    )


def album_rips(data: bytes | None) -> list[dict[str, Any]]:
    """Read the rips an album folder's manifest holds; none if there is no file.

    The manifest lies beside the log and, like it, takes every rip of the
    folder: a Copy after a Test, or one more track of the album.
    """
    if data is None:
        return []
    try:
        document = json.loads(data.decode("utf-8"))
        require_document(document, "album", fields={"rips"})
        rips = document["rips"]
        if not isinstance(rips, list) or any(not isinstance(rip, dict) for rip in rips):
            raise ValueError("Album manifest rips must be a list of documents")
    except (UnicodeError, ValueError) as error:
        raise ValueError(
            "The album manifest is not an OpenAudioCopy manifest"
        ) from error
    return rips


def album_rip(rips: list[dict[str, Any]], job_id: str) -> dict[str, Any]:
    """Find one extraction among an album's rips."""
    for rip in rips:
        plan = rip.get("plan")
        if isinstance(plan, dict) and plan.get("job_id") == job_id:
            return rip
    raise ValueError("The album manifest does not record this extraction")


def album_manifest(rips: list[dict[str, Any]]) -> dict[str, Any]:
    return {**document_header("album"), "rips": rips}


def album_manifest_bytes(rips: list[dict[str, Any]]) -> bytes:
    text = json.dumps(album_manifest(rips), indent=2, ensure_ascii=False, default=str)
    return (text + "\n").encode("utf-8")
