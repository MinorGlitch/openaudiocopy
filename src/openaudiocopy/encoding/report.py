"""File-conversion receipts refreshed from durable output task results."""

from dataclasses import asdict
from pathlib import Path
from typing import Any

from openaudiocopy.core.models.codec import ValidationKind
from openaudiocopy.core.models.encoding import CommandSettings
from openaudiocopy.outputs.manifest import tags_document
from openaudiocopy.outputs.report_paths import ReportPaths

from .model import AudioFileInput, EncodingRequest, EncodingSnapshot, EncodingStatus


def task_document(task: EncodingSnapshot) -> dict[str, object]:
    request = task.request
    source: dict[str, Any] = {
        "path": request.source.path,
        "digest": asdict(request.source.digest),
    }
    if isinstance(request.source, AudioFileInput):
        source["sha256"] = request.source.sha256
    if request.source.processing is not None:
        source["processing"] = asdict(request.source.processing)

    loudness = None
    if task.loudness is not None:
        value = task.loudness
        loudness = {
            "method": "ReplayGain 2 / BS.1770",
            "target_lufs": -18.0,
            "track_lufs": value.track.lufs,
            "track_gain_db": value.track.gain_db,
            "track_peak": value.track.peak,
            "album_lufs": value.album.lufs if value.album else None,
            "album_gain_db": value.album.gain_db if value.album else None,
            "album_peak": value.album.peak if value.album else None,
        }

    paths = ReportPaths(
        task.request.report_directory or task.request.source.path.parent.parent,
        task.request.private_report_paths,
    )
    document: dict[str, Any] = {
        "identifier": task.identifier,
        "source": source,
        "destination": request.destination,
        "codec": request.preset.codec,
        "status": task.status,
        "done_frames": task.done_frames,
        "attempts": task.attempts,
        "settings": {
            "audio": asdict(request.preset.settings),
            "write_tags": request.preset.write_tags,
            "embed_cover": request.preset.embed_cover,
            "replay_gain": request.preset.replay_gain,
            "deemphasis": request.preset.deemphasis,
        },
        "encoder": asdict(request.identity),
    }
    if task.error:
        document["error"] = task.error
    if task.validation is not None:
        document["validation"] = asdict(task.validation)
    if loudness is not None:
        document["loudness"] = loudness
    if request.tags.values or request.tags.pictures:
        document["tags"] = tags_document(request.tags)
    if request.track_numbers:
        document["track_numbers"] = request.track_numbers
    if request.emphasis:
        document["emphasis"] = [asdict(region) for region in request.emphasis]
    if request.metadata_warnings:
        document["warnings"] = request.metadata_warnings
    return paths.document(document)


def diagnostic_directory(request: EncodingRequest) -> Path | None:
    if isinstance(request.source, AudioFileInput):
        return request.report_directory
    return request.source.path.parent


def write_conversion_report(
    directory: Path, snapshots: tuple[EncodingSnapshot, ...]
) -> None:
    lines = ["OpenAudioCopy file conversion", "", "Inputs were opened read-only.", ""]
    for task in snapshots:
        request = task.request
        paths = ReportPaths(directory, request.private_report_paths)
        lines.extend(
            [
                f"Input: {paths.file(request.source.path)}",
                f"Output: {paths.file(request.destination)}",
                f"Format: {request.preset.codec.upper()} ({request.preset.name})",
                f"Status: {task.status.value}",
                f"Attempt: {task.attempts}",
                f"Input PCM SHA-256: {request.source.digest.sha256}",
            ]
        )
        if task.status == EncodingStatus.COMPLETE and not task.error:
            if isinstance(request.preset.settings, CommandSettings):
                lines.append(
                    "Command-line encoder: its exit code was checked; the "
                    "output was not decoded."
                )
            validation = task.validation
            if validation is not None:
                if validation.kind == ValidationKind.IDENTICAL_PCM:
                    lines.append(
                        "Output decoded PCM matches the corrected audio."
                        if validation.deemphasis_applied
                        else "Output decoded PCM matches the validated input."
                    )
                else:
                    lines.extend(
                        [
                            "Lossy output validated; exact source PCM equality "
                            "is not guaranteed.",
                            f"Decoded PCM SHA-256: {validation.decoded.sha256}",
                            f"Decoded frames: {validation.decoded.frames}",
                            f"Encoder delay: {validation.encoder_delay}; "
                            f"padding: {validation.encoder_padding} "
                            f"({validation.encoded_sample_rate} Hz samples)",
                        ]
                    )
                if validation.deemphasis_applied:
                    lines.append("CD de-emphasis applied: 50/15 microseconds.")
        if task.error:
            lines.append("Details: " + paths.diagnostic(task.error))
        lines.extend("Note: " + text for text in request.metadata_warnings)
        lines.append("")
    temporary = directory / ".conversion.log.tmp"
    temporary.write_text("\n".join(lines), encoding="utf-8")
    temporary.replace(directory / "conversion.log")
