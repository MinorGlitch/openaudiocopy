"""Measure each audio pregap through the ordinary corrected reading pipeline."""

from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode, ReadSession
from openaudiocopy.core.extraction.edges import BoundaryReader
from openaudiocopy.core.extraction.samples import ZERO_CORRECTION, read_samples
from openaudiocopy.core.extraction.secure.reader import SecureReader
from openaudiocopy.core.extraction.sequential import ShortReadError
from openaudiocopy.core.models.audio import MissingSamples
from openaudiocopy.core.models.disc import DriveInfo, TrackKind
from openaudiocopy.core.models.recovery import SecureSettings
from openaudiocopy.core.models.units import (
    SampleFrameOffset,
    SampleRange,
    SectorCount,
    sector_position,
)
from openaudiocopy.core.pcm.silence import SilenceMeasurement, SilenceMeter

DEFAULT_BLOCK_SECTORS = SectorCount(20)


class GapStatus(StrEnum):
    SILENT = "Silent"
    SOUND = "Contains audio"
    INCONCLUSIVE = "Inconclusive"
    EMPTY = "No gap"


@dataclass(frozen=True, slots=True)
class GapResult:
    track_number: int
    extent: SampleRange | None
    status: GapStatus
    measurement: SilenceMeasurement | None = None
    reason: str = ""


@dataclass(frozen=True, slots=True)
class GapProgress:
    track_number: int
    completed_frames: int
    total_frames: int


def analyze_gaps(
    session: ReadSession,
    drive: DriveInfo,
    cancel: CancellationToken,
    *,
    correction: SampleFrameOffset = ZERO_CORRECTION,
    secure: SecureSettings | None = None,
    overread: bool = False,
    block_sectors: SectorCount = DEFAULT_BLOCK_SECTORS,
    progress: Callable[[GapProgress], None] | None = None,
    track_numbers: tuple[int, ...] | None = None,
) -> tuple[GapResult, ...]:
    if (
        type(correction) is not int
        or type(block_sectors) is not int
        or not 1 <= block_sectors <= 1024
    ):
        raise ValueError("Invalid gap read settings")

    layout = session.layout
    regions = tuple(
        SampleRange(sector_position(start), sector_position(end))
        for start, end in layout.audio_regions()
    )
    results = []
    for track in layout.tracks:
        cancel.check()
        if track.kind != TrackKind.AUDIO or (
            track_numbers is not None and track.number not in track_numbers
        ):
            continue
        if not track.pregap_known:
            results.append(
                GapResult(
                    track.number, None, GapStatus.INCONCLUSIVE, reason="Gap unknown"
                )
            )
            continue

        extent = SampleRange(
            sector_position(track.pregap_start), sector_position(track.start)
        )
        if progress is not None:
            progress(GapProgress(track.number, 0, extent.frames))
        if not extent.frames:
            results.append(GapResult(track.number, extent, GapStatus.EMPTY))
            continue
        available = next(
            (
                region
                for region in regions
                if region.start <= extent.start and extent.end <= region.end
            ),
            None,
        )
        if available is None:
            results.append(
                GapResult(
                    track.number,
                    extent,
                    GapStatus.INCONCLUSIVE,
                    reason="Gap crosses an unavailable audio boundary",
                )
            )
            continue

        results.append(
            _measure_gap(
                session,
                drive,
                cancel,
                track_number=track.number,
                extent=extent,
                available=available,
                correction=correction,
                secure=secure,
                overread=overread,
                block_sectors=block_sectors,
                progress=progress,
            )
        )

    cancel.check()
    return tuple(results)


def _measure_gap(
    session: ReadSession,
    drive: DriveInfo,
    cancel: CancellationToken,
    *,
    track_number: int,
    extent: SampleRange,
    available: SampleRange,
    correction: SampleFrameOffset,
    secure: SecureSettings | None,
    overread: bool,
    block_sectors: SectorCount,
    progress: Callable[[GapProgress], None] | None,
) -> GapResult:
    meter = SilenceMeter(extent)
    reason = ""
    secure_reader: SecureReader | None = None
    try:
        reader: ReadSession = session
        if overread:
            boundary = BoundaryReader(session, available)
            boundary.prepare(
                extent.shifted(correction),
                cancel,
                c2=secure is not None and secure.use_c2,
            )
            reader, available = boundary, boundary.available
        if secure is not None:
            secure_reader = SecureReader(reader, drive, available, secure)
            reader = secure_reader
        for block in read_samples(
            reader,
            extent,
            available,
            session.layout.media_id,
            SectorCount(min(block_sectors, drive.max_read_sectors)),
            cancel,
            correction=correction,
            missing=MissingSamples.PAD_SILENCE,
        ):
            meter.update(block)
            if progress is not None:
                progress(
                    GapProgress(
                        track_number,
                        block.start + block.frames - extent.start,
                        extent.frames,
                    )
                )
    except ShortReadError as error:
        reason = str(error)
    except DeviceError as error:
        if error.code not in (
            DeviceErrorCode.READ_FAILED,
            DeviceErrorCode.TIMEOUT,
            DeviceErrorCode.OUT_OF_RANGE,
            DeviceErrorCode.UNSUPPORTED,
        ):
            raise
        reason = str(error)

    # Silence measured in audio the drive could not confirm proves nothing.
    suspicious = secure_reader is not None and bool(
        secure_reader.report.suspicious_ranges
    )
    if suspicious:
        reason = reason or "The drive did not return this audio consistently"

    measured = meter.measurement()
    if suspicious or not measured.complete:
        status = GapStatus.INCONCLUSIVE
        reason = reason or "Some gap samples were unavailable"
    else:
        status = (
            GapStatus.SOUND if measured.first_sound is not None else GapStatus.SILENT
        )
    return GapResult(
        track_number=track_number,
        extent=extent,
        status=status,
        measurement=measured,
        reason=reason,
    )
