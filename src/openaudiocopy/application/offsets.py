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
    shared_offsets,
)
from openaudiocopy.external.accuraterip.provider import AccurateRipProvider
from openaudiocopy.external.resources import FetchMode

from .calibration import measure_offset
from .writing.calibration import is_offset_test_disc, read_offset_test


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
    if any(result.offset.frames not in item.offsets for item in record.calibrations):
        raise ValueError("Published offset conflicts with saved disc calibrations")
    if record.origin in (OffsetOrigin.UNCONFIGURED, OffsetOrigin.PUBLISHED):
        updated = replace(
            record,
            frames=result.offset.frames,
            origin=OffsetOrigin.PUBLISHED,
            published_frames=result.offset.frames,
            published_sha256=result.source_sha256,
            published_confirmations=result.offset.confirmations,
        )
    else:
        updated = replace(
            record,
            published_frames=result.offset.frames,
            published_sha256=result.source_sha256,
            published_confirmations=result.offset.confirmations,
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
    return OffsetUpdate(updated, _calibration_detail(updated, result.offsets))


def measure_with_test_cd(
    drive: HardwareDrive,
    record: DriveOffset,
    cancel: CancellationToken,
) -> OffsetUpdate:
    """EAC's Detect read sample offset with its offset test CD.

    The value is the drive's read offset when the CD was written with the
    writer's correct write offset. On a CD written with no write offset it is
    the combined read/write offset of the writer and this drive, for Drive
    Options' combined correction.
    """
    if drive.identity != record.identity:
        raise ValueError("Drive identity differs from offset settings")
    if not is_offset_test_disc(drive.layout):
        raise ValueError("Insert an offset test CD")
    search = read_offset_test(drive, cancel)
    if search.offset is None:
        raise ValueError("Found CD: EAC Offset CD. Passage Not Found.")
    if not search.confirmed:
        raise ValueError(
            "Found CD: EAC Offset CD. The marker was found, but the read does "
            "not match the test CD; no offset was taken."
        )
    updated = replace(record, frames=search.offset, origin=OffsetOrigin.TEST_CD)
    return OffsetUpdate(
        updated,
        f"Found CD: EAC Offset CD. Sample offset: {search.offset:+d}. Written "
        "with no write offset, this is the combined read/write offset of the "
        "writer and this drive.",
    )


def _calibration_detail(record: DriveOffset, offsets: tuple[int, ...]) -> str:
    """Say what a calibration disc showed and how far the drive's offset is settled."""
    pressings = ""
    if len(offsets) > 1:
        pressings = (
            f"This CD matches {len(offsets)} offsets, one for each of its pressings "
            "in AccurateRip. "
        )
    discs = len(record.calibrations)
    if record.origin == OffsetOrigin.CALIBRATED:
        assert record.frames is not None
        if record.frames == record.published_frames:
            return (
                f"{pressings}It confirms the published correction of "
                f"{record.frames:+d} samples."
            )
        return f"{pressings}{discs} discs agree on {record.frames:+d} samples."

    possible = ", ".join(f"{value:+d}" for value in shared_offsets(record))
    return (
        f"{pressings}{discs} of 3 distinct calibration discs collected; possible "
        f"corrections so far: {possible}. Save these results, then use another "
        "unrelated album."
    )
