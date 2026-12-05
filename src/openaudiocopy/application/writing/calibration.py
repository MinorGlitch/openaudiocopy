"""Write and measure EAC's offset test CD through the ordinary recorder and reader."""

from collections.abc import Callable
from dataclasses import dataclass, replace

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.devices import AudioDrive
from openaudiocopy.core.extraction.samples import read_samples
from openaudiocopy.core.identifiers import cddb_id
from openaudiocopy.core.models.disc import DiscLayout, TrackKind
from openaudiocopy.core.models.units import (
    SampleFramePosition,
    SampleRange,
    SectorCount,
)
from openaudiocopy.core.offsets import write_offset
from openaudiocopy.core.writing.devices import Progress, WritableMedia, WriteOptions
from openaudiocopy.core.writing.offset_test_disc import (
    DISC_ID,
    SEARCH_SECTOR,
    SEARCH_SECTORS,
    SECTOR_FRAMES,
    MarkerSearch,
    search_marker,
)
from openaudiocopy.devices.hardware.capabilities import HardwareIdentity
from openaudiocopy.devices.hardware.drive import HardwareDrive
from openaudiocopy.devices.writing.offsets import WriterOffset, WriterOffsetOrigin

from .calibration_files import (
    BurnedCalibrationDisc,
    CalibrationDisc,
    create_test_disc,
    load_test_disc,
    offset_test_project,
    save_test_receipt,
    validate_test_id,
)
from .service import WritingService

__all__ = [
    "BurnedCalibrationDisc",
    "CalibrationDisc",
    "CalibrationMeasurement",
    "calibrated_offset",
    "create_test_disc",
    "is_offset_test_disc",
    "load_test_disc",
    "measure_test_disc",
    "read_offset_test",
    "write_offset_test_cd",
    "write_test_disc",
]


@dataclass(frozen=True, slots=True)
class CalibrationMeasurement:
    test_id: str
    writer_identity: HardwareIdentity
    reader_identity: HardwareIdentity
    read_correction: int | None
    search: MarkerSearch

    def __post_init__(self) -> None:
        validate_test_id(self.test_id)
        if not isinstance(self.writer_identity, HardwareIdentity) or not isinstance(
            self.reader_identity, HardwareIdentity
        ):
            raise ValueError("Calibration requires recorder and reader identities")
        if self.read_correction is not None and (
            type(self.read_correction) is not int or abs(self.read_correction) > 999999
        ):
            raise ValueError("Invalid reader correction")

    @property
    def combined_frames(self) -> int | None:
        """EAC's value for a disc written with no write offset."""
        return self.search.offset if self.search.confirmed else None

    @property
    def writer_frames(self) -> int | None:
        combined = self.combined_frames
        if combined is None or self.read_correction is None:
            return None
        return write_offset(combined, self.read_correction)


def write_offset_test_cd(
    service: WritingService,
    media: WritableMedia,
    options: WriteOptions,
    cancel: CancellationToken,
    progress: Progress,
) -> None:
    """EAC's Create Offset Test CD: write the disc with the given write offset.

    With no write offset the disc measures the combined read/write offset of
    this writer and a reader; with the writer's correct offset it measures any
    reader's own read offset. The disc is filled with noise data.
    """
    if options.simulate:
        raise ValueError("An offset test CD must be written, not simulated")
    effective = replace(options, verify=False)
    result = service.write(offset_test_project(), media, effective, cancel, progress)
    if result.status == "Cancelled":
        raise JobCancelled("Offset test writing was cancelled")
    if not result.written:
        raise ValueError(result.error or "The offset test CD was not written")


def write_test_disc(
    service: WritingService,
    test: CalibrationDisc,
    media: WritableMedia,
    options: WriteOptions,
    cancel: CancellationToken,
    progress: Progress,
) -> BurnedCalibrationDisc:
    if options.simulate:
        raise ValueError("An offset test must be written, not simulated")
    effective = replace(options, write_offset=0, verify=False)
    result = service.write(test.project, media, effective, cancel, progress)
    try:
        save_test_receipt(test, result, effective)
    except OSError as error:
        if result.written:
            result = replace(
                result,
                warnings=(
                    *result.warnings,
                    "The test disc was written, but its record could not be saved. "
                    f"Keep this window open to measure it: {error}",
                ),
            )
        else:
            raise
    if result.status == "Cancelled":
        raise JobCancelled("Offset test writing was cancelled")
    if not result.written:
        raise ValueError(result.error or "The offset test was not written")
    return BurnedCalibrationDisc(test=test, result=result)


def is_offset_test_disc(layout: DiscLayout) -> bool:
    """Whether a disc is EAC's offset test CD, recognised by its CDDB ID."""
    return (
        len(layout.tracks) == 1
        and len(layout.sessions) == 1
        and layout.tracks[0].kind == TrackKind.AUDIO
        and layout.tracks[0].start == 0
        and cddb_id(layout) == DISC_ID
    )


def read_offset_test(
    drive: AudioDrive,
    cancel: CancellationToken,
) -> MarkerSearch:
    """EAC's search on an offset test CD: forty sectors from sector 111,091.

    The sectors are read as the drive returns them, without a read offset.
    """
    cancel.check()
    layout = drive.layout
    if not is_offset_test_disc(layout):
        raise ValueError("Insert an offset test CD")
    first = SEARCH_SECTOR * SECTOR_FRAMES
    requested = SampleRange(
        SampleFramePosition(first),
        SampleFramePosition(first + SEARCH_SECTORS * SECTOR_FRAMES),
    )
    available = SampleRange(
        SampleFramePosition(0),
        SampleFramePosition(int(layout.lead_out) * SECTOR_FRAMES),
    )
    with drive.open(layout.media_id, cancel=cancel) as session:
        blocks = read_samples(
            session,
            requested,
            available,
            layout.media_id,
            SectorCount(min(32, drive.info.max_read_sectors)),
            cancel,
        )
        window = b"".join(block.pcm for block in blocks)
        cancel.check()
    return search_marker(window)


def measure_test_disc(
    burned: BurnedCalibrationDisc,
    drive: AudioDrive,
    reader_identity: HardwareIdentity,
    read_correction: int | None,
    cancel: CancellationToken,
    progress: Callable[[int, int], None] = lambda *_: None,
) -> CalibrationMeasurement:
    cancel.check()
    if isinstance(drive, HardwareDrive) and drive.identity != reader_identity:
        raise ValueError("The calibration reader identity changed")
    if read_correction is not None and (
        type(read_correction) is not int or abs(read_correction) > 999999
    ):
        raise ValueError("Invalid reader correction")
    if not is_offset_test_disc(drive.layout):
        raise ValueError("Insert the recorded offset test disc")
    search = read_offset_test(drive, cancel)
    progress(1, 1)
    return CalibrationMeasurement(
        test_id=burned.test.test_id,
        writer_identity=burned.test.writer_identity,
        reader_identity=reader_identity,
        read_correction=read_correction,
        search=search,
    )


def calibrated_offset(
    burned: BurnedCalibrationDisc, measurement: CalibrationMeasurement
) -> WriterOffset:
    if (
        measurement.test_id != burned.test.test_id
        or measurement.writer_identity != burned.test.writer_identity
    ):
        raise ValueError("The measurement belongs to a different test burn")
    if measurement.combined_frames is None:
        raise ValueError(
            "The marker was not found, or the read does not match the test disc"
        )
    if measurement.writer_frames is None:
        raise ValueError(
            "Configure the reader's correction before saving a writer offset"
        )
    return WriterOffset(
        identity=measurement.writer_identity,
        frames=measurement.writer_frames,
        origin=WriterOffsetOrigin.CALIBRATED,
        test_id=measurement.test_id,
        reader_identity=measurement.reader_identity,
        read_correction=measurement.read_correction,
        measured_frames=measurement.combined_frames,
    )
