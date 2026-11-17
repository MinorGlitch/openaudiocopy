"""Repair results supplement the original read log; it never rewrites it."""

import json
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path

from openaudiocopy.application.repair_model import RepairProposal
from openaudiocopy.core.jobs.model import OutputFileResult
from openaudiocopy.core.models.units import SampleFramePosition, SampleRange
from openaudiocopy.core.models.verification import (
    VerificationResult,
    VerificationStatus,
)
from openaudiocopy.core.verification.ctdb.disc import STRIDE_FRAMES
from openaudiocopy.core.verification.ctdb.model import CTDBMatch, CTDBResult
from openaudiocopy.outputs.report_paths import ReportPaths
from openaudiocopy.outputs.verification import accuraterip_document, ctdb_document
from openaudiocopy.persistence.documents import report_header


def repair_report(
    proposal: RepairProposal,
    outputs: tuple[OutputFileResult, ...],
    *,
    prepared: bool = False,
    cue_sheets: tuple[Path, ...] = (),
    playlists: tuple[Path, ...] = (),
) -> tuple[dict[str, object], str]:
    paths = ReportPaths.for_job(proposal.context.original)
    repair = proposal.repair
    database = proposal.context.database
    verified = CTDBResult(
        status=VerificationStatus.VERIFIED,
        detail="Repaired audio matched CRC and every recovery signature",
        disc_id=database.disc.identifier,
        source_sha256=database.source_sha256,
        matches=(
            CTDBMatch(
                entry_id=repair.entry_id,
                confidence=repair.confidence,
                offset_frames=repair.offset_frames,
                crc32=repair.repaired_crc32,
            ),
        ),
        checksum_window=SampleRange(
            start=SampleFramePosition(database.disc.start_sector * 588 + STRIDE_FRAMES),
            end=SampleFramePosition(
                database.disc.start_sector * 588 + database.disc.window_end
            ),
        ),
        database_entries=len(database.entries),
        total_confidence=sum(entry.confidence for entry in database.entries),
    )
    frames = sorted({change.word // 2 for change in repair.corrections})
    ranges: list[list[int]] = []
    for frame in frames:
        if ranges and ranges[-1][1] == frame:
            ranges[-1][1] = frame + 1
        else:
            ranges.append([frame, frame + 1])
    time_label = "Prepared" if prepared else "Completed"
    report: dict[str, object] = {
        **report_header("repair"),
        "recorded_at": datetime.now(UTC).isoformat(),
        "status": "Prepared" if prepared else "Completed",
        "source_pcm_sha256": proposal.context.source.sha256,
        "repair": asdict(repair),
        "changed_frame_ranges": [{"start": start, "end": end} for start, end in ranges],
        "source_missing_ranges": [
            asdict(r) for r in proposal.context.source.missing_ranges
        ],
        "outputs": [asdict(output) for output in outputs],
        "cue_sheets": cue_sheets,
        "playlists": playlists,
        "verification": {
            "ctdb": ctdb_document(verified),
            "accuraterip": accuraterip_document(
                VerificationResult(
                    status=VerificationStatus.NOT_RUN,
                    detail="Not checked after repair",
                )
            ),
        },
    }
    lines = [
        "",
        "CTDB repair",
        f"{time_label}: {report['recorded_at']}",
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
