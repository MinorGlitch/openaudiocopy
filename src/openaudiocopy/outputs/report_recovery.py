"""Database recovery supplements the optical read report."""

from openaudiocopy.core.models.database_recovery import DatabaseRecovery

from .report_accuraterip import verification_lines
from .report_paths import ReportPaths


def recovery_text(record: DatabaseRecovery, paths: ReportPaths) -> str:
    lines = [
        "",
        "Database recovery",
        f"Result: {record.status}",
        paths.diagnostic(record.detail),
    ]
    if record.method:
        lines.append(f"Recovery method: {record.method}")
    if record.completed:
        lines.append("Original Test and Copy results above remain unchanged.")
        lines.append("Recovered output was checked before publication.")
    for number, result in record.accuraterip:
        lines.append(f"Track {number:2d}: AccurateRip {result.display_status}")
        lines.extend(verification_lines(result))
    if record.repair is not None:
        repair = record.repair
        frames = len({change.word // 2 for change in repair.corrections})
        lines += [
            f"CTDB reference: {repair.entry_id}; confidence {repair.confidence}",
            f"Comparison offset: {repair.offset_frames:+d} stereo sample frames",
            f"Corrected: {frames} stereo sample frames",
            f"CTDB CRC: {repair.original_crc32:08X} -> {repair.repaired_crc32:08X}",
            "Repaired audio: CTDB CRC and all recovery signatures verified.",
        ]
    lines.append("End of database recovery report")
    return "\n".join(lines) + "\n"
