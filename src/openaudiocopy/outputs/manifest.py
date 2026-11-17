"""Explicit extraction reports; queue bookkeeping stays in the private database."""

import hashlib
from dataclasses import asdict
from typing import Any

from openaudiocopy.core.jobs.model import JobResult, PassResult, RunDetails, TrackResult
from openaudiocopy.core.models.checksums import ChecksumResult
from openaudiocopy.core.models.encoding import AudioTags, OutputPreset
from openaudiocopy.core.models.recovery import NO_RECOVERY
from openaudiocopy.core.planning.plan import ExtractionPlan
from openaudiocopy.persistence.documents import report_header

from .report_paths import ReportPaths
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
    }
    if reading.recovery != NO_RECOVERY:
        document["recovery"] = asdict(reading.recovery)
    if reading.edges:
        document["edges"] = [asdict(edge) for edge in reading.edges]
    return document


def _track_document(track: TrackResult) -> dict[str, Any]:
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
    }


def _result_document(result: JobResult) -> dict[str, Any]:
    document: dict[str, Any] = {
        "job_id": result.job_id,
        "phase": result.phase,
        "operation": result.operation,
        "virtual_source": result.virtual_source,
        "offset_description": result.offset_description,
        "details": _run_details(result.details) if result.details is not None else None,
        "tracks": [_track_document(track) for track in result.tracks],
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
    # These are retained source observations, not queue scheduling state.
    if result.saved_audio is not None:
        document["saved_audio"] = asdict(result.saved_audio)
    if result.repair_audio is not None:
        document["repair_audio"] = asdict(result.repair_audio)
    if result.database_recovery:
        recovery = []
        for attempt in result.database_recovery:
            saved: dict[str, Any] = asdict(attempt)
            saved["accuraterip"] = [
                {"number": number, "result": accuraterip_document(check)}
                for number, check in attempt.accuraterip
            ]
            recovery.append(saved)
        document["database_recovery"] = recovery
    if result.earlier_attempts:
        document["earlier_attempts"] = [
            _result_document(attempt) for attempt in result.earlier_attempts
        ]
    if result.before_database_recovery is not None:
        document["before_database_recovery"] = _result_document(
            result.before_database_recovery
        )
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
    document = {
        **report_header("extraction"),
        "plan": planned,
        "pcm": {"sample_rate": 44100, "channels": 2, "sample_format": "s16le"},
        "result": _result_document(result) if result is not None else None,
    }
    return ReportPaths(plan.output_directory, plan.private_report_paths).document(
        document
    )
