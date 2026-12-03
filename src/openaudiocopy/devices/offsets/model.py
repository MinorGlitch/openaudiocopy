"""Per-drive corrections and calibration results from distinct discs."""

import re
from dataclasses import dataclass, replace
from enum import StrEnum

from openaudiocopy.core.verification.accuraterip.offset import CalibrationResult
from openaudiocopy.devices.hardware.capabilities import HardwareIdentity


class OffsetOrigin(StrEnum):
    UNCONFIGURED = "unconfigured"
    MANUAL = "manual"
    PUBLISHED = "published lookup"
    CALIBRATED = "calibrated"
    # EAC's offset test CD, read as EAC's Detect read sample offset does.
    TEST_CD = "offset test CD"


@dataclass(frozen=True, slots=True)
class DiscCalibration:
    disc_id: str
    toc_hash: str
    source_sha256: str
    frames: int
    tracks: tuple[int, ...]

    def __post_init__(self) -> None:
        if not re.fullmatch(
            r"dBAR-\d{3}-[a-f0-9]{8}-[a-f0-9]{8}-[a-f0-9]{8}\.bin", self.disc_id
        ):
            raise ValueError("Invalid calibration disc identifier")
        for digest in (self.toc_hash, self.source_sha256):
            if not re.fullmatch(r"[a-f0-9]{64}", digest):
                raise ValueError("Invalid calibration response digest")
        if type(self.frames) is not int or not -1763 <= self.frames <= 1763:
            raise ValueError("Calibration offset outside the search window")
        if not 6 <= len(self.tracks) <= 99 or self.tracks != tuple(
            sorted(set(self.tracks))
        ):
            raise ValueError("Calibration requires at least six distinct tracks")
        if any(type(track) is not int or not 1 <= track <= 99 for track in self.tracks):
            raise ValueError("Invalid calibration track")


@dataclass(frozen=True, slots=True)
class DriveOffset:
    identity: HardwareIdentity
    frames: int | None = None
    origin: OffsetOrigin = OffsetOrigin.UNCONFIGURED
    published_frames: int | None = None
    published_sha256: str | None = None
    calibrations: tuple[DiscCalibration, ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.origin, OffsetOrigin):
            raise ValueError("Unknown offset origin")
        for value in (self.frames, self.published_frames):
            if value is not None and (
                type(value) is not int or not -999999 <= value <= 999999
            ):
                raise ValueError("Invalid drive correction")
        if (self.origin == OffsetOrigin.UNCONFIGURED) != (self.frames is None):
            raise ValueError("Configured correction and its source must agree")
        if (self.published_frames is None) != (self.published_sha256 is None):
            raise ValueError("Published correction needs its source digest")
        if self.published_sha256 is not None and not re.fullmatch(
            r"[a-f0-9]{64}", self.published_sha256
        ):
            raise ValueError("Invalid published offset digest")
        if len(self.calibrations) > 10 or len(
            {item.toc_hash for item in self.calibrations}
        ) != len(self.calibrations):
            raise ValueError("Calibration discs must have distinct geometry")
        if len({item.disc_id for item in self.calibrations}) != len(self.calibrations):
            raise ValueError("Repeated AccurateRip disc identity")
        if (
            self.origin == OffsetOrigin.PUBLISHED
            and self.frames != self.published_frames
        ):
            raise ValueError("Published correction differs from lookup")
        if self.origin == OffsetOrigin.CALIBRATED:
            required = 1 if self.frames == self.published_frames else 3
            if len(self.calibrations) < required or any(
                item.frames != self.frames for item in self.calibrations
            ):
                raise ValueError("Not enough calibration discs agree on the offset")

    @property
    def description(self) -> str:
        if self.frames is None:
            count = len(self.calibrations)
            return f"Offset not configured; {count} calibration discs saved"
        return f"Offset {self.frames:+d} frames, {self.origin.value}"


def add_calibration(record: DriveOffset, result: CalibrationResult) -> DriveOffset:
    frames = result.offset
    if frames is None:
        raise ValueError(
            "Calibration is inconclusive: need six unambiguous agreeing tracks"
        )
    if record.published_frames is not None and record.published_frames != frames:
        raise ValueError(
            "Disc disagrees with the published drive correction; "
            "possible pressing difference"
        )
    if record.origin == OffsetOrigin.CALIBRATED and record.frames != frames:
        raise ValueError(
            "Disc disagrees with the calibrated correction; saved offset retained"
        )
    if any(item.frames != frames for item in record.calibrations):
        raise ValueError("Calibration discs disagree; saved offset retained")
    entry = DiscCalibration(
        result.disc_id,
        result.toc_hash,
        result.source_sha256,
        frames,
        tuple(item.track for item in result.tracks),
    )
    calibrations = tuple(
        item
        for item in record.calibrations
        if item.toc_hash != entry.toc_hash and item.disc_id != entry.disc_id
    )
    calibrations = (*calibrations[-9:], entry)
    required = 1 if record.published_frames == frames else 3
    if len(calibrations) >= required:
        return replace(
            record,
            frames=frames,
            origin=OffsetOrigin.CALIBRATED,
            calibrations=calibrations,
        )
    return replace(record, calibrations=calibrations)
