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
    # Applied from EAC's Detect read sample offset with one CD in AccurateRip,
    # before calibration has the discs to settle the offset itself.
    DETECTED = "detected from one CD"


# A published correction confirmed by more drives than this refuses a
# calibration disc that disagrees with it, as in EAC.
VETO_CONFIRMATIONS = 6


@dataclass(frozen=True, slots=True)
class DiscCalibration:
    disc_id: str
    toc_hash: str
    source_sha256: str
    # The offsets at which at least six of its tracks matched: one for each
    # pressing of the disc in AccurateRip.
    offsets: tuple[int, ...]
    tracks: tuple[int, ...]

    def __post_init__(self) -> None:
        if not re.fullmatch(
            r"dBAR-\d{3}-[a-f0-9]{8}-[a-f0-9]{8}-[a-f0-9]{8}\.bin", self.disc_id
        ):
            raise ValueError("Invalid calibration disc identifier")
        for digest in (self.toc_hash, self.source_sha256):
            if not re.fullmatch(r"[a-f0-9]{64}", digest):
                raise ValueError("Invalid calibration response digest")
        if (
            not 1 <= len(self.offsets) <= 99
            or self.offsets != tuple(sorted(set(self.offsets)))
            or any(
                type(offset) is not int or not -1763 <= offset <= 1763
                for offset in self.offsets
            )
        ):
            raise ValueError("Calibration offsets outside the search window")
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
    # Drives of this model that confirmed the published correction in
    # AccurateRip. None when it was looked up before OAC saved the number.
    published_confirmations: int | None = None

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
        if self.published_confirmations is not None and (
            self.published_frames is None
            or type(self.published_confirmations) is not int
            or not 0 <= self.published_confirmations <= 255
        ):
            raise ValueError("Invalid published offset confirmations")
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
                self.frames not in item.offsets for item in self.calibrations
            ):
                raise ValueError("Not enough calibration discs agree on the offset")

    @property
    def published_veto(self) -> bool:
        """Whether a disc that disagrees with the published correction is refused.

        As in EAC, only a correction confirmed by more than six drives refuses
        it; a weaker one leaves the drive's offset to three key discs. A number
        that was never saved counts as confirmed.
        """
        if self.published_frames is None:
            return False
        confirmations = self.published_confirmations
        return confirmations is None or confirmations > VETO_CONFIRMATIONS

    @property
    def measured_read(self) -> tuple[int, str] | None:
        """The drive's read offset from evidence, with where it comes from.

        A calibrated or detected offset was measured on this drive; otherwise
        AccurateRip's published offset for the model. A typed or test-CD value
        is not evidence of the read offset alone, so it is never used here.
        """
        if self.frames is not None and self.origin in (
            OffsetOrigin.CALIBRATED,
            OffsetOrigin.DETECTED,
        ):
            return self.frames, self.origin.value
        if self.published_frames is not None:
            count = self.published_confirmations
            source = "AccurateRip" if count is None else f"AccurateRip, {count} drives"
            return self.published_frames, source
        return None

    @property
    def description(self) -> str:
        if self.frames is None:
            count = len(self.calibrations)
            return f"Offset not configured; {count} calibration discs saved"
        return f"Offset {self.frames:+d} frames, {self.origin.value}"


def add_calibration(record: DriveOffset, result: CalibrationResult) -> DriveOffset:
    """Add a disc's calibration to a drive's offset record.

    The disc gives one offset for each of its pressings in AccurateRip. It
    confirms the published correction when that is one of them, and is refused
    when not, unless few drives confirmed the correction. Otherwise three
    distinct discs must share exactly one offset.
    """
    offsets = result.offsets
    if not offsets:
        raise ValueError(
            "Calibration is inconclusive: no offset matched six tracks of this CD"
        )
    published = record.published_frames
    if published is not None and published not in offsets:
        if record.published_veto:
            raise ValueError(
                "None of this CD's pressings in AccurateRip agrees with the "
                "published drive correction"
            )
        # Few drives confirmed it: three key discs settle the offset instead.
        published = None
    if record.origin == OffsetOrigin.CALIBRATED and record.frames not in offsets:
        raise ValueError(
            "Disc disagrees with the calibrated correction; saved offset retained"
        )

    # Every disc read so far, this one included if it was read before, must
    # share an offset with it.
    shared = set(offsets).intersection(*(item.offsets for item in record.calibrations))
    if not shared:
        raise ValueError("Calibration discs disagree; saved offset retained")
    # The same disc read again replaces its earlier result.
    earlier = tuple(
        item
        for item in record.calibrations
        if item.toc_hash != result.toc_hash and item.disc_id != result.disc_id
    )

    entry = DiscCalibration(
        result.disc_id,
        result.toc_hash,
        result.source_sha256,
        offsets,
        tuple(item.track for item in result.tracks),
    )
    calibrations = (*earlier[-9:], entry)
    if published is not None:
        frames = published
    elif record.origin == OffsetOrigin.CALIBRATED:
        frames = record.frames
    elif len(calibrations) >= 3 and len(shared) == 1:
        frames = next(iter(shared))
    else:
        return replace(record, calibrations=calibrations)
    return replace(
        record, frames=frames, origin=OffsetOrigin.CALIBRATED, calibrations=calibrations
    )


def shared_offsets(record: DriveOffset) -> tuple[int, ...]:
    """The offsets every calibration disc of a record agrees with."""
    if not record.calibrations:
        return ()
    shared = set(record.calibrations[0].offsets).intersection(
        *(item.offsets for item in record.calibrations[1:])
    )
    return tuple(sorted(shared))
