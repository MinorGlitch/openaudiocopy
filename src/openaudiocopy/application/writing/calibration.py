"""Write and measure offset tests through the ordinary recorder and sample reader."""

from collections.abc import Callable
from dataclasses import dataclass, replace

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.devices import AudioDrive
from openaudiocopy.core.extraction.samples import read_samples
from openaudiocopy.core.models.disc import TrackKind
from openaudiocopy.core.models.units import (
    SampleFramePosition,
    SampleRange,
    SectorCount,
)
from openaudiocopy.core.writing.calibration import (
    SEARCH_FRAMES,
    TEST_FRAMES,
    TEST_SECTORS,
    WINDOW_FRAMES,
    WINDOW_STARTS,
    WindowMatch,
    combined_offset,
    match_window,
    validate_test_id,
)
from openaudiocopy.core.writing.devices import Progress, WritableMedia, WriteOptions
from openaudiocopy.devices.hardware.capabilities import HardwareIdentity
from openaudiocopy.devices.hardware.drive import HardwareDrive
from openaudiocopy.devices.writing.offsets import WriterOffset, WriterOffsetOrigin

from .calibration_files import (
    BurnedCalibrationDisc,
    CalibrationDisc,
    check_test_disc,
    create_test_disc,
    load_test_disc,
    save_test_receipt,
)
from .service import WritingService

__all__ = [
    "BurnedCalibrationDisc",
    "CalibrationDisc",
    "CalibrationMeasurement",
    "calibrated_offset",
    "create_test_disc",
    "load_test_disc",
    "measure_test_disc",
    "write_test_disc",
]


@dataclass(frozen=True, slots=True)
class CalibrationMeasurement:
    test_id: str
    writer_identity: HardwareIdentity
    reader_identity: HardwareIdentity
    read_correction: int | None
    windows: tuple[WindowMatch, ...]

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
        return combined_offset(self.windows)

    @property
    def writer_frames(self) -> int | None:
        combined = self.combined_frames
        if combined is None or self.read_correction is None:
            return None
        return self.read_correction - combined


def write_test_disc(
    service: WritingService,
    test: CalibrationDisc,
    media: WritableMedia,
    options: WriteOptions,
    cancel: CancellationToken,
    progress: Progress,
) -> BurnedCalibrationDisc:
    if media.recorder.identifier != test.writer_identity.device_id:
        raise ValueError("The offset test belongs to a different recorder")
    if options.simulate:
        raise ValueError("An offset test must be written, not simulated")
    check_test_disc(test, cancel)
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


def measure_test_disc(
    burned: BurnedCalibrationDisc,
    drive: AudioDrive,
    reader_identity: HardwareIdentity,
    read_correction: int | None,
    cancel: CancellationToken,
    progress: Callable[[int, int], None] = lambda *_: None,
) -> CalibrationMeasurement:
    cancel.check()
    if drive.info.identifier != reader_identity.device_id or (
        isinstance(drive, HardwareDrive) and drive.identity != reader_identity
    ):
        raise ValueError("The calibration reader identity changed")
    if read_correction is not None and (
        type(read_correction) is not int or abs(read_correction) > 999999
    ):
        raise ValueError("Invalid reader correction")
    layout = drive.layout
    if (
        len(layout.tracks) != 1
        or len(layout.sessions) != 1
        or layout.tracks[0].kind != TrackKind.AUDIO
        or layout.tracks[0].start != 0
        or layout.lead_out != TEST_SECTORS
    ):
        raise ValueError("Insert the recorded offset test disc")
    check_test_disc(burned.test, cancel)

    available = SampleRange(SampleFramePosition(0), SampleFramePosition(TEST_FRAMES))
    windows = []
    with drive.open(layout.media_id, cancel=cancel) as session:
        for number, start in enumerate(WINDOW_STARTS, 1):
            requested = SampleRange(
                SampleFramePosition(start - SEARCH_FRAMES),
                SampleFramePosition(start + WINDOW_FRAMES + SEARCH_FRAMES),
            )
            blocks = read_samples(
                session,
                requested,
                available,
                layout.media_id,
                SectorCount(min(32, drive.info.max_read_sectors)),
                cancel,
            )
            observed = b"".join(block.pcm for block in blocks)
            windows.append(match_window(burned.test.test_id, start, observed))
            progress(number, len(WINDOW_STARTS))
        cancel.check()

    return CalibrationMeasurement(
        test_id=burned.test.test_id,
        writer_identity=burned.test.writer_identity,
        reader_identity=reader_identity,
        read_correction=read_correction,
        windows=tuple(windows),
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
        raise ValueError("The test windows do not establish one consistent offset")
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
