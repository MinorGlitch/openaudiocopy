"""Discover layout in a media-checked session without changing the loaded drive."""

from collections.abc import Callable

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import AudioDrive, DeviceError, DeviceErrorCode
from openaudiocopy.core.layout.detection import detect_layout
from openaudiocopy.core.layout.discovery import (
    DiscoveryProgress,
    LayoutDiscoveryResult,
    LayoutIssue,
)
from openaudiocopy.core.layout.settings import GapMethod, GapSettings
from openaudiocopy.devices.hardware.drive import HardwareDrive
from openaudiocopy.devices.hardware.gap_settings import GapRecord, GapSettingsStore


def discover_drive_layout(
    drive: AudioDrive,
    cancel: CancellationToken,
    *,
    include_indices: bool = True,
    progress: Callable[[DiscoveryProgress], None] | None = None,
    settings: GapSettings | None = None,
    store: GapSettingsStore | None = None,
    track_numbers: tuple[int, ...] | None = None,
) -> LayoutDiscoveryResult:
    cancel.check()
    settings = settings or GapSettings()
    original = drive.layout
    if track_numbers is not None and (
        not track_numbers
        or not set(track_numbers).issubset(t.number for t in original.tracks)
    ):
        raise ValueError("Select existing tracks for gap discovery")
    if isinstance(drive, HardwareDrive):
        saved = store.load(drive.identity) if store is not None else None
        selected = saved.settings if saved is not None else settings
        with drive.inspect(cancel) as session:
            if session.layout != original:
                raise DeviceError(
                    DeviceErrorCode.MEDIA_CHANGED, "The loaded disc layout changed"
                )
            result = detect_layout(
                session,
                cancel,
                include_indices=include_indices,
                progress=progress,
                settings=selected,
                preferred=saved.preferred if saved is not None else None,
                track_numbers=track_numbers,
            )
            session.check_media(cancel)
        cancel.check()
        if (
            store is not None
            and drive.identity is not None
            and result.method is not None
            and all(
                t.pregap_known and (not include_indices or t.indices_complete)
                for t in result.layout.tracks
            )
        ):
            store.save(drive.identity, GapRecord(selected, GapMethod(result.method)))
        return result

    if drive.info.virtual:
        # Virtual layouts declare their boundaries. No timed simulation or audio
        # analysis is needed to report information already supplied by the source.
        issues = tuple(
            LayoutIssue(
                track_number=track.number,
                message="The virtual source does not declare all gap/index boundaries.",
            )
            for track in original.tracks
            if track_numbers is None or track.number in track_numbers
            if not track.pregap_known
            or (include_indices and not track.indices_complete)
        )
        cancel.check()
        return LayoutDiscoveryResult(layout=original, issues=issues)

    raise DeviceError(
        DeviceErrorCode.UNSUPPORTED,
        "This source does not provide addressed subchannel discovery",
    )
