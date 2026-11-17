"""Final checks shared by drive-read repairs and saved-file repairs."""

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.verification.ctdb.accumulator import CTDBAccumulator
from openaudiocopy.core.verification.ctdb.disc import STRIDE_FRAMES

from .analysis import RepairPlan
from .records import LANES, RecoveryRecord


def validate_plan(
    audio: CTDBAccumulator, repair: RepairPlan, recovery: RecoveryRecord
) -> None:
    entry = recovery.entry
    first = (audio.disc.start_sector * 588 + STRIDE_FRAMES + repair.offset_frames) * 2
    last = (
        audio.disc.start_sector * 588 + audio.disc.window_end + repair.offset_frames
    ) * 2
    if (
        repair.entry_id != entry.identifier
        or repair.confidence != entry.confidence
        or repair.confidence <= 0
        or repair.recovery_sha256 != recovery.source_sha256
        or repair.repaired_crc32 != entry.crc32
        or repair.original_crc32 != audio.crc(repair.offset_frames)
        or any(not first <= c.word < last for c in repair.corrections)
    ):
        raise ValueError("Repair proposal differs from its validated reference")


def validate_repaired(
    audio: CTDBAccumulator,
    repair: RepairPlan,
    recovery: RecoveryRecord,
    cancel: CancellationToken,
) -> None:
    offset = repair.offset_frames
    if not audio.complete(offset) or audio.crc(offset) != recovery.entry.crc32:
        raise ValueError("Repaired audio failed CTDB checksum validation")
    count = len(recovery.planes)
    for lane in range(LANES):
        if lane % 64 == 0:
            cancel.check()
        if audio.column(offset, lane)[:count] != recovery.column(lane):
            raise ValueError("Repaired audio failed CTDB recovery-signature validation")
