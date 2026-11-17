"""File-processing receipts without invented optical-read or verification results."""

import json
from dataclasses import asdict

from openaudiocopy.core.pcm.checksums import PcmDigest
from openaudiocopy.outputs.manifest import preset_document
from openaudiocopy.outputs.report_paths import ReportPaths
from openaudiocopy.persistence.documents import report_header

from .model import SplitPlan, SplitResult


def save_report(
    plan: SplitPlan, result: SplitResult, inputs: dict[str, PcmDigest]
) -> None:
    paths = ReportPaths(plan.directory, plan.options.private_report_paths)
    manifest = {
        **report_header("cue-split"),
        "cue": {"path": str(plan.cue_path), "sha256": plan.cue_sha256},
        "mode": plan.options.mode.value,
        "metadata_preference": plan.options.metadata_preference.value,
        "private_report_paths": plan.options.private_report_paths,
        "metadata": {
            "album": asdict(plan.document.album),
            "tags": plan.document.tags,
            "tracks": [
                {
                    "number": track.number,
                    "title": track.title,
                    "performer": track.performer,
                    "composer": track.composer,
                    "tags": track.tags,
                }
                for track in plan.document.tracks
            ],
        },
        "sources": [
            {
                "name": paths.file(source.name),
                "path": str(source.audio.path),
                "digest": asdict(inputs[source.name])
                if source.name in inputs
                else None,
            }
            for source in plan.sources
        ],
        "layout": {
            "sources": [asdict(source) for source in plan.layout.sources],
            "output": asdict(plan.layout.output),
            "files": [
                {
                    "filename": item.output.filename,
                    "pieces": [asdict(piece) for piece in item.pieces],
                }
                for item in plan.layout.files
            ],
        },
        "presets": [preset_document(preset) for preset in plan.options.encodings],
        "warnings": plan.warnings,
        "result": {
            "status": result.status,
            "outputs": [asdict(output) for output in result.outputs],
            "processing": [asdict(item) for item in result.processing],
            "error": result.error,
            "cue_sheets": result.cue_sheets,
        },
    }
    path = plan.directory / "split.json"
    with path.open("x", encoding="utf-8") as stream:
        json.dump(
            paths.document(manifest), stream, indent=2, ensure_ascii=False, default=str
        )
        stream.write("\n")
    lines = [
        "OpenAudioCopy CUE splitting",
        "",
        f"CUE sheet: {paths.file(plan.cue_path)}",
        f"Mode: {plan.options.mode.value}",
        f"Preferred metadata: {plan.options.metadata_preference.value}",
        f"Status: {result.status}",
        "",
    ]
    lines.extend(paths.diagnostic(warning) for warning in plan.warnings)
    for item in result.processing:
        lines.extend(
            [
                "",
                f"Filename {paths.file(item.filename)}",
                f"Source CRC {item.source_digest.crc32}",
                f"Output CRC {item.output_digest.crc32}",
                f"Output sample frames {item.output_digest.frames}",
            ]
        )
    for output in result.outputs:
        lines.extend(
            [
                "",
                f"Checked output {paths.file(output.path)}",
                f"Encoder input CRC {output.digest.crc32}",
                f"Encoder input SHA-256 {output.digest.sha256}",
            ]
        )
        if output.validation is not None:
            checked = output.validation
            if checked.deemphasis_applied:
                lines.append("CD de-emphasis applied: 50/15 microseconds.")
            lines.extend(
                [
                    f"Validation: {checked.kind.value}",
                    f"Decoded output CRC {checked.decoded.crc32}",
                    f"Decoded output SHA-256 {checked.decoded.sha256}",
                ]
            )
    if result.error:
        lines.extend(["", paths.diagnostic(result.error)])
    (plan.directory / "split.log").write_text("\n".join(lines) + "\n", encoding="utf-8")
