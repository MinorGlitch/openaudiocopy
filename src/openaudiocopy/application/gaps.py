"""Own the disc lifetime for gap measurements; no outputs or library writes."""

from collections.abc import Callable
from dataclasses import dataclass

from openaudiocopy.core.analysis.gaps import GapProgress, GapResult, analyze_gaps
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import AudioDrive, DeviceError, DeviceErrorCode
from openaudiocopy.core.extraction.samples import ZERO_CORRECTION
from openaudiocopy.core.models.disc import DiscLayout
from openaudiocopy.core.models.recovery import SecureSettings
from openaudiocopy.core.models.units import SampleFrameOffset
from openaudiocopy.devices.hardware.session import HardwareSession


@dataclass(frozen=True, slots=True)
class GapAnalysis:
    layout: DiscLayout
    correction: SampleFrameOffset
    gaps: tuple[GapResult, ...]


def analyze_drive_gaps(
    drive: AudioDrive,
    cancel: CancellationToken,
    *,
    correction: SampleFrameOffset = ZERO_CORRECTION,
    secure: SecureSettings | None = None,
    overread: bool = False,
    progress: Callable[[GapProgress], None] | None = None,
    track_numbers: tuple[int, ...] | None = None,
) -> GapAnalysis:
    layout = drive.layout
    with drive.open(layout.media_id, cancel=cancel) as session:
        if session.layout != layout:
            raise DeviceError(DeviceErrorCode.MEDIA_CHANGED, "The loaded disc changed")
        gaps = analyze_gaps(
            session,
            drive.info,
            cancel,
            correction=correction,
            secure=secure,
            overread=overread,
            progress=progress,
            track_numbers=track_numbers,
        )
        if isinstance(session, HardwareSession):
            session.check_media(cancel)
        cancel.check()

    cancel.check()
    return GapAnalysis(layout, correction, gaps)
