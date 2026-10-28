"""File-processing receipts without invented optical-read or verification results."""

import json
from dataclasses import asdict

from openaudiocopy.core.pcm.checksums import PcmDigest
from openaudiocopy.outputs.report_paths import ReportPaths

from .model import SplitPlan, SplitResult


def save_report(
    plan: SplitPlan, result: SplitResult, inputs: dict[str, PcmDigest]
) -> None:
    paths = ReportPaths(plan.directory, plan.options.private_report_paths)
    manifest = {
        "schema_version": 1,
        "operation": "cue-split",
        "cue": {"path": str(plan.cue_path), "sha256": plan.cue_sha256},
        "mode": plan.options.mode.value,
        "metadata_preference": plan.options.metadata_preference.value,
        "private_report_paths": plan.options.private_report_paths,
        "document": asdict(plan.document),
        "sources": [
            {
                "name": paths.file(source.name),
                "path": str(source.audio.path),
                "identity": source.audio.identity,
                "digest": asdict(inputs[source.name])
                if source.name in inputs
                else None,
            }
            for source in plan.sources
        ],
        "layout": asdict(plan.layout),
        "presets": [asdict(preset) for preset in plan.options.encodings],
        "warnings": plan.warnings,
        "result": asdict(result),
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
