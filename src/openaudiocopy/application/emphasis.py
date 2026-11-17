"""Inspect pre-emphasis through the ordinary exclusive drive session."""

from collections.abc import Callable

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import AudioDrive
from openaudiocopy.core.layout.emphasis import EmphasisDetection, detect_emphasis
from openaudiocopy.core.layout.interfaces import SubchannelSession
from openaudiocopy.devices.hardware.drive import HardwareDrive


def detect_drive_emphasis(
    drive: AudioDrive,
    cancel: CancellationToken,
    progress: Callable[[int], None] = lambda _: None,
) -> EmphasisDetection:
    cancel.check()
    if isinstance(drive, HardwareDrive):
        with drive.inspect(cancel) as session:
            result = detect_emphasis(session, cancel, progress)
            session.check_media(cancel)
        return result
    with drive.open(drive.layout.media_id, cancel=cancel) as session:
        if not isinstance(session, SubchannelSession):
            return EmphasisDetection(
                drive.layout, ("This drive cannot read subchannel indications.",)
            )
        return detect_emphasis(session, cancel, progress)
