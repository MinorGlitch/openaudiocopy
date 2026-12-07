"""Inspect and measure first-track hidden audio using ordinary drive sessions."""

from collections.abc import Callable
from dataclasses import dataclass, replace

from openaudiocopy.core.analysis.gaps import GapProgress
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import AudioDrive
from openaudiocopy.core.extraction.samples import ZERO_CORRECTION
from openaudiocopy.core.layout.first_pregap import (
    FirstPregapDiscovery,
    detect_first_pregap,
)
from openaudiocopy.core.layout.settings import GapSettings
from openaudiocopy.core.models.recovery import SecureSettings
from openaudiocopy.core.models.units import SampleFrameOffset
from openaudiocopy.devices.hardware.drive import HardwareDrive
from openaudiocopy.devices.hardware.gap_settings import GapSettingsStore

from .gaps import GapAnalysis, analyze_drive_gaps
from .layout import discover_drive_layout


@dataclass(frozen=True, slots=True)
class HiddenAudioDiscovery:
    drive: AudioDrive
    discovery: FirstPregapDiscovery


@dataclass(frozen=True, slots=True)
class HiddenAudioAnalysis:
    drive: AudioDrive
    discovery: FirstPregapDiscovery
    analysis: GapAnalysis


def discover_hidden_audio(
    drive: AudioDrive,
    cancel: CancellationToken,
    *,
    settings: GapSettings | None = None,
    store: GapSettingsStore | None = None,
) -> HiddenAudioDiscovery:
    """Establish the usable extent, including positions ordinary F4 does not probe."""
    cancel.check()
    settings = settings or GapSettings()
    if isinstance(drive, HardwareDrive):
        saved = store.load(drive.identity) if store is not None else None
        policy = (saved.settings if saved is not None else settings).policy()
        with drive.inspect(cancel) as session:
            if session.reads_subchannel:
                discovery = detect_first_pregap(session, cancel, policy=policy)
            else:
                discovery = FirstPregapDiscovery(
                    layout=drive.layout,
                    reached_limit=False,
                    reason="This drive path reads no subchannel",
                    subchannel=False,
                )
            session.check_media(cancel)
        first = discovery.layout.tracks[0]
        if not first.pregap_known and first.start > 0:
            # Drives without usable raw Q may still expose the ordinary first
            # pregap through B/C. Neither method can extend it below zero.
            ordinary = discover_drive_layout(
                drive,
                cancel,
                include_indices=False,
                settings=settings,
                store=store,
            )
            discovery = replace(discovery, layout=ordinary.layout)
        drive = drive.with_layout(discovery.layout)
    else:
        discovery = FirstPregapDiscovery(
            layout=drive.layout,
            reached_limit=False,
            reason="This source supplies its own first-pregap boundary.",
        )

    cancel.check()
    return HiddenAudioDiscovery(drive=drive, discovery=discovery)


def analyze_hidden_audio(
    drive: AudioDrive,
    cancel: CancellationToken,
    *,
    settings: GapSettings | None = None,
    store: GapSettingsStore | None = None,
    correction: SampleFrameOffset = ZERO_CORRECTION,
    secure: SecureSettings | None = None,
    overread: bool = False,
    progress: Callable[[GapProgress], None] | None = None,
) -> HiddenAudioAnalysis:
    found = discover_hidden_audio(drive, cancel, settings=settings, store=store)
    drive = found.drive
    analysis = analyze_drive_gaps(
        drive,
        cancel,
        correction=correction,
        secure=secure,
        overread=overread,
        progress=progress,
        track_numbers=(drive.layout.tracks[0].number,),
    )
    cancel.check()
    return HiddenAudioAnalysis(
        drive=drive, discovery=found.discovery, analysis=analysis
    )
