"""Repair evidence supplements the original read log; it never rewrites it."""

import json
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path

from openaudiocopy.application.repair_model import RepairProposal
from openaudiocopy.core.jobs.model import OutputFileResult
from openaudiocopy.outputs.report_paths import ReportPaths


def repair_report(
    proposal: RepairProposal,
    outputs: tuple[OutputFileResult, ...],
    *,
    prepared: bool = False,
) -> tuple[dict[str, object], str]:
    paths = ReportPaths.for_job(proposal.context.original)
    repair = proposal.repair
    frames = sorted({change.word // 2 for change in repair.corrections})
    ranges: list[list[int]] = []
    for frame in frames:
        if ranges and ranges[-1][1] == frame:
            ranges[-1][1] = frame + 1
        else:
            ranges.append([frame, frame + 1])
    time_field = "prepared_at" if prepared else "completed_at"
    time_label = "Prepared" if prepared else "Completed"
    report: dict[str, object] = {
        "schema_version": 1,
        time_field: datetime.now(UTC).isoformat(),
        "source_pcm_sha256": proposal.context.source.sha256,
        "lookup_sha256": proposal.context.database.source_sha256,
        "repair": asdict(repair),
        "changed_frame_ranges": ranges,
        "source_missing_ranges": [
            asdict(r) for r in proposal.context.source.missing_ranges
        ],
        "outputs": [asdict(output) for output in outputs],
        "ctdb": "Verified after repair; CRC and every recovery signature matched",
        "accuraterip": (
            "Not rechecked after repair; earlier results describe the read audio"
        ),
    }
    lines = [
        "",
        "CTDB repair",
        f"{time_label}: {report[time_field]}",
        f"Reference: {repair.entry_id}; confidence {repair.confidence}",
        f"Comparison offset: {repair.offset_frames:+d} stereo sample frames",
        f"Changed: {len(repair.corrections)} words "
        f"in {len(frames)} stereo sample frames",
        f"CTDB CRC: {repair.original_crc32:08X} -> {repair.repaired_crc32:08X}",
        "Repaired audio: CTDB CRC and all recovery signatures verified.",
        "Outputs replaced after decoded PCM validation. "
        "Original read results above remain historical.",
        "AccurateRip was not rechecked after repair. "
        "No new Test or Copy pass was performed.",
        "Repair applies only inside the CTDB checksum window; "
        "excluded boundaries are unchanged.",
        "Detailed corrections and source hashes: repair.json",
    ]
    if proposal.context.plan.normalization.enabled:
        lines.append(
            "Normalization was recalculated from repaired source audio "
            "before output publication."
        )
    if proposal.context.source.missing_ranges:
        lines.append(
            "Reported silence padding outside the repair window remains unchanged."
        )
    for output in outputs:
        if output.processing is not None and proposal.context.plan.effective_trim:
            trim = output.processing.trim
            lines.append(
                f"  {paths.file(output.path)}: "
                f"removed {trim.leading_frames // 588} leading "
                f"and {trim.trailing_frames // 588} trailing silent sectors "
                "after repair"
            )
        lines.append(
            f"  {paths.file(output.path)}: Rendered source PCM "
            f"CRC {output.digest.crc32}; "
            f"SHA-256 {output.digest.sha256}"
        )
    return paths.document(report), "\n".join(lines) + "\n"


def write_repair_report(path: Path, report: dict[str, object]) -> None:
    path.write_text(
        json.dumps(report, indent=2, ensure_ascii=False, default=str) + "\n",
        encoding="utf-8",
    )
