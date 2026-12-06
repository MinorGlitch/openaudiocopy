"""Offset configuration use cases, separate from native I/O and Qt."""

from collections.abc import Callable
from dataclasses import dataclass, replace

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.offsets import OffsetCdMeaning, OffsetCdReading, read_offset_cd
from openaudiocopy.core.verification.accuraterip.disc import (
    disc_id,
    verification_unavailable_reason,
)
from openaudiocopy.devices.hardware.detection.run import EdgeReads, read_edges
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
    # What an offset test CD's measurement is, for a test CD.
    offset_cd: OffsetCdReading | None = None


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
    published = result.offset.frames
    if record.origin in (OffsetOrigin.UNCONFIGURED, OffsetOrigin.PUBLISHED):
        updated = replace(
            record,
            frames=published,
            origin=OffsetOrigin.PUBLISHED,
            published_frames=published,
            published_sha256=result.source_sha256,
            published_confirmations=result.offset.confirmations,
        )
        detail = (
            f"AccurateRip publishes {published:+d} samples for this drive model. "
            "It is not measured on this drive."
        )
    else:
        updated = replace(
            record,
            published_frames=published,
            published_sha256=result.source_sha256,
            published_confirmations=result.offset.confirmations,
        )
        # The drive's own correction stays; say whether the two agree.
        detail = f"AccurateRip publishes {published:+d} samples for this drive model."
        if record.frames is not None:
            agreement = "agrees with" if record.frames == published else "differs from"
            detail = (
                f"AccurateRip publishes {published:+d} samples for this drive "
                f"model, which {agreement} this drive's {record.origin.value} "
                f"correction of {record.frames:+d} samples. That correction is kept."
            )
    return OffsetUpdate(updated, detail)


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
    *,
    burned_with: int | None = None,
    typed_read: int | None = None,
) -> OffsetUpdate:
    """EAC's Detect read sample offset with its offset test CD.

    What the value is depends on how the CD was burned (see core.offsets):
    burned_with is the write offset OAC burned this drive's test CD with, from
    its own report, or None when OAC did not burn it. The record changes only
    when the value is the drive's read offset, or may be, as EAC takes it.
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

    evidence = test_cd_read_offset(record, typed_read)
    reading = read_offset_cd(
        search.offset,
        burned_with=burned_with,
        read=evidence[0] if evidence is not None else None,
    )
    measured = reading.measured
    if reading.meaning == OffsetCdMeaning.COMBINED:
        detail = (
            "OAC burned this CD here with no write offset: this is the combined "
            "read/write offset."
        )
        if evidence is None:
            detail += (
                " The write offset needs the drive's read offset: enter it, or "
                "look it up in Configure drive offset."
            )
        elif record.frames != evidence[0]:
            in_use = "none" if record.frames is None else f"{record.frames:+d}"
            detail += (
                f" The read offset in use ({in_use}) differs from {evidence[1]} "
                f"({evidence[0]:+d})."
            )
        return OffsetUpdate(record, detail, reading)

    updated = replace(record, frames=measured, origin=OffsetOrigin.TEST_CD)
    if reading.meaning == OffsetCdMeaning.READ_OFFSET:
        assert burned_with is not None
        detail = (
            f"OAC burned this CD here with write offset {burned_with:+d}: this is "
            "the read offset."
        )
    else:
        detail = (
            f"Found CD: EAC Offset CD. Sample offset: {measured:+d}. If it was "
            "burned with no write offset, this is the combined offset instead."
        )
    return OffsetUpdate(updated, detail, reading)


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


NO_CD_FOUND = "No CD Found"
TYPED_READ = "entered by you"


def test_cd_read_offset(
    record: DriveOffset, typed: int | None = None
) -> tuple[int, str] | None:
    """The read offset a test CD's write offset is worked out from, with its
    source.

    A measured offset comes first, then AccurateRip's published one. A typed
    offset can be a correction chosen for another reason, such as 0 on a drive
    whose read and write offsets cancel, so it is used only when neither is
    known: one typed in Drive Options and not saved yet, else a saved one. A
    value taken from a test CD is left out, because it may be the combined
    offset.
    """
    evidence = record.measured_read
    if evidence is not None:
        return evidence
    if typed is not None:
        return typed, TYPED_READ
    if record.frames is not None and record.origin == OffsetOrigin.MANUAL:
        return record.frames, TYPED_READ
    return None


def typed_read_offset(record: DriveOffset, typed: int | None = None) -> int | None:
    """The read offset typed in Drive Options, saved or not."""
    if typed is not None:
        return typed
    if record.origin == OffsetOrigin.MANUAL:
        return record.frames
    return None


OFFSET_TEST_CD = "EAC Offset CD"


@dataclass(frozen=True, slots=True)
class OffsetDetection:
    """EAC's Detect read sample offset correction: one pass over the CD."""

    overread: EdgeReads
    # EAC's Found CD: the offset test CD, the album AccurateRip knows, or none.
    found_cd: str
    # The sample offset to apply, when the CD settles one.
    offset: int | None
    # The drive's offset record with this CD's result, for saving.
    record: DriveOffset
    detail: str
    # For an offset test CD OAC burned on this drive with no write offset: the
    # sample offset is the combined read/write offset, and with the drive's
    # read offset known, this is its write offset as EAC defines it, worked out
    # from that read offset, with its source (see test_cd_read_offset).
    combined: bool = False
    write_offset: int | None = None
    read_offset: tuple[int, str] | None = None

    @property
    def read_to_apply(self) -> int | None:
        """The read offset Apply sets: the CD's sample offset, or for a
        combined measurement the read offset the write offset came from."""
        if self.combined:
            return None if self.read_offset is None else self.read_offset[0]
        return self.offset

    @property
    def overread_needed(self) -> bool:
        """EAC's Apply ticks Overread when the drive reads the edge needed."""
        read = self.read_to_apply
        return read is not None and self.overread.covers(read)


def _combined_detection(
    edges: EdgeReads,
    record: DriveOffset,
    reading: OffsetCdReading,
    typed_read: int | None,
) -> OffsetDetection:
    """A test CD this drive burned with no write offset: Apply sets the write
    offset and the read offset it was worked out from."""
    evidence = test_cd_read_offset(record, typed_read)
    if evidence is None or reading.write is None:
        detail = (
            "This is the combined read/write offset. Enter the drive's read "
            "offset, or look it up in Configure drive offset, to work out its "
            "write offset."
        )
        return OffsetDetection(
            edges, OFFSET_TEST_CD, reading.measured, record, detail, combined=True
        )

    read, source = evidence
    saved = record
    detail = f"Apply sets Write Offset {reading.write:+d}."
    if record.frames != read:
        # The read offset used is not the one saved: a value typed but not
        # yet saved, or AccurateRip's published one.
        origin = OffsetOrigin.MANUAL if source == TYPED_READ else OffsetOrigin.PUBLISHED
        saved = replace(record, frames=read, origin=origin)
        detail = (
            f"Apply sets Read Offset {read:+d} and Write Offset {reading.write:+d}."
        )
    typed = typed_read_offset(record, typed_read)
    if typed is not None and typed != read:
        detail = (
            f"The write offset uses the read offset {read:+d} ({source}). An "
            "entered read offset is used only when none is measured or "
            f"published. {detail}"
        )
    return OffsetDetection(
        edges,
        OFFSET_TEST_CD,
        reading.measured,
        saved,
        detail,
        combined=True,
        write_offset=reading.write,
        read_offset=evidence,
    )


def detect_read_offset(
    drive: HardwareDrive,
    record: DriveOffset,
    provider: AccurateRipProvider,
    cancel: CancellationToken,
    mode: FetchMode,
    *,
    album: str,
    burned_with: int | None = None,
    typed_read: int | None = None,
    progress: Callable[[str], None] = lambda _text: None,
) -> OffsetDetection:
    """Test overreading, find the CD and measure its sample offset.

    EAC finds the CD in a table of pressings built into it; OAC knows EAC's
    offset test CD and any CD in AccurateRip, whose name is `album`.
    burned_with is the write offset OAC burned this drive's test CD with,
    from its own report, or None when OAC did not burn it. typed_read is a
    read offset typed in Drive Options and not saved yet.
    """
    progress("Detecting overreading")
    with drive.inspect(cancel) as session:
        edges = read_edges(session, drive.layout, cancel)

    if is_offset_test_disc(drive.layout):
        progress("Searching the offset test CD")
        try:
            update = measure_with_test_cd(
                drive, record, cancel, burned_with=burned_with, typed_read=typed_read
            )
        except ValueError as error:
            return OffsetDetection(edges, OFFSET_TEST_CD, None, record, str(error))
        reading = update.offset_cd
        assert reading is not None
        if reading.meaning != OffsetCdMeaning.COMBINED:
            return OffsetDetection(
                edges, OFFSET_TEST_CD, reading.measured, update.record, update.detail
            )
        return _combined_detection(edges, record, reading, typed_read)

    # Found only when AccurateRip knows the CD; the lookup is cached for the
    # calibration that follows.
    progress("Looking up the CD in AccurateRip")
    if reason := verification_unavailable_reason(drive.layout):
        return OffsetDetection(edges, NO_CD_FOUND, None, record, reason)
    snapshot = provider.lookup(disc_id(drive.layout), cancel, mode)
    if snapshot.database is None:
        return OffsetDetection(edges, NO_CD_FOUND, None, record, snapshot.detail)
    found = album or "Audio CD in AccurateRip"
    try:
        update = calibrate_offset(drive, record, provider, cancel, mode, progress)
    except ValueError as error:
        return OffsetDetection(edges, found, None, record, str(error))
    offsets = update.record.calibrations[-1].offsets
    offset = None
    if len(offsets) == 1:
        offset = offsets[0]
    elif update.record.frames in offsets:
        # A CD of several pressings settles the offset the drive's record holds.
        offset = update.record.frames
    if offset is None:
        return OffsetDetection(edges, found, None, update.record, update.detail)

    # As in EAC, Apply takes this CD's offset. Until three discs settle it,
    # it is kept as detected from one CD, with the disc saved for calibration.
    saved = update.record
    if saved.origin != OffsetOrigin.CALIBRATED or saved.frames != offset:
        saved = replace(saved, frames=offset, origin=OffsetOrigin.DETECTED)
    return OffsetDetection(edges, found, offset, saved, update.detail)
