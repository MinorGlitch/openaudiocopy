"""Offset configuration use cases, separate from native I/O and Qt."""

from collections.abc import Callable
from dataclasses import dataclass, replace

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.verification.accuraterip.disc import (
    disc_id,
    verification_unavailable_reason,
)
from openaudiocopy.devices.hardware.drive import HardwareDrive
from openaudiocopy.devices.offsets.model import (
    DriveOffset,
    OffsetOrigin,
    add_calibration,
)
from openaudiocopy.external.accuraterip.provider import AccurateRipProvider
from openaudiocopy.external.resources import FetchMode

from .calibration import measure_offset


@dataclass(frozen=True, slots=True)
class OffsetUpdate:
    record: DriveOffset
    detail: str


def lookup_offset(
    record: DriveOffset,
    provider: AccurateRipProvider,
    cancel: CancellationToken,
    mode: FetchMode,
) -> OffsetUpdate:
    result = provider.drive_offset(record.identity.model, cancel, mode)
    if result.offset is None:
        return OffsetUpdate(record, result.detail)
    if (
        record.origin == OffsetOrigin.CALIBRATED
        and record.frames != result.offset.frames
    ):
        raise ValueError(
            "Published offset conflicts with saved calibration; correction retained"
        )
    if any(item.frames != result.offset.frames for item in record.calibrations):
        raise ValueError("Published offset conflicts with saved disc calibrations")
    if record.origin in (OffsetOrigin.UNCONFIGURED, OffsetOrigin.PUBLISHED):
        updated = replace(
            record,
            frames=result.offset.frames,
            origin=OffsetOrigin.PUBLISHED,
            published_frames=result.offset.frames,
            published_sha256=result.source_sha256,
        )
    else:
        updated = replace(
            record,
            published_frames=result.offset.frames,
            published_sha256=result.source_sha256,
        )
    return OffsetUpdate(updated, result.detail)


def calibrate_offset(
    drive: HardwareDrive,
    record: DriveOffset,
    provider: AccurateRipProvider,
    cancel: CancellationToken,
    mode: FetchMode,
    progress: Callable[[str], None],
) -> OffsetUpdate:
    if drive.identity != record.identity:
        raise ValueError("Drive identity differs from offset settings")
    if reason := verification_unavailable_reason(drive.layout):
        raise ValueError(reason)
    snapshot = provider.lookup(disc_id(drive.layout), cancel, mode)
    if snapshot.database is None:
        raise ValueError(snapshot.detail)
    result = measure_offset(
        drive,
        snapshot.database,
        cancel,
        secure=drive.secure_settings,
        progress=progress,
    )
    updated = add_calibration(record, result)
    if updated.origin == OffsetOrigin.CALIBRATED:
        detail = f"Calibration agrees across {len(updated.calibrations)} disc(s)."
    else:
        detail = (
            f"{len(updated.calibrations)} of 3 distinct calibration discs collected. "
            "Save these results, then use another unrelated album."
        )
    return OffsetUpdate(updated, detail)
