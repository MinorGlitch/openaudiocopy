"""File-conversion receipts refreshed from durable output task results."""

from pathlib import Path

from openaudiocopy.core.models.codec import ValidationKind
from openaudiocopy.outputs.report_paths import ReportPaths

from .model import AudioFileInput, EncodingRequest, EncodingSnapshot, EncodingStatus


def diagnostic_directory(request: EncodingRequest) -> Path | None:
    if isinstance(request.artifact, AudioFileInput):
        return request.report_directory
    return request.artifact.path.parent


def write_conversion_report(
    directory: Path, snapshots: tuple[EncodingSnapshot, ...]
) -> None:
    lines = ["OpenAudioCopy file conversion", "", "Inputs were opened read-only.", ""]
    for task in snapshots:
        request = task.request
        paths = ReportPaths(directory, request.private_report_paths)
        lines.extend(
            [
                f"Input: {paths.file(request.artifact.path)}",
                f"Output: {paths.file(request.destination)}",
                f"Format: {request.preset.codec.upper()} ({request.preset.name})",
                f"Status: {task.status.value}",
                f"Attempt: {task.attempts}",
                f"Input PCM SHA-256: {request.artifact.digest.sha256}",
            ]
        )
        if task.status == EncodingStatus.COMPLETE and not task.error:
            validation = task.validation
            if validation is not None:
                if validation.kind == ValidationKind.IDENTICAL_PCM:
                    lines.append("Output decoded PCM matches the validated input.")
                else:
                    lines.extend(
                        [
                            "Lossy output validated; exact source PCM equality "
                            "is not guaranteed.",
                            f"Decoded PCM SHA-256: {validation.decoded.sha256}",
                            f"Decoded frames: {validation.decoded.frames}",
                            f"Encoder delay: {validation.encoder_delay}; "
                            f"padding: {validation.encoder_padding}",
                        ]
                    )
        if task.error:
            lines.append("Details: " + paths.diagnostic(task.error))
        lines.extend("Note: " + text for text in request.metadata_warnings)
        lines.append("")
    temporary = directory / ".conversion.log.tmp"
    temporary.write_text("\n".join(lines), encoding="utf-8")
    temporary.replace(directory / "conversion.log")
