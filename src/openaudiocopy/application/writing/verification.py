"""Compare the written program area using the ordinary corrected reading path."""

from collections.abc import Iterator
from dataclasses import dataclass

from openaudiocopy.core.comparison.model import CompareOptions, ScanResult
from openaudiocopy.core.comparison.scan import compare_pcm
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import AudioDrive
from openaudiocopy.core.extraction.edges import BoundaryReader
from openaudiocopy.core.extraction.samples import read_samples
from openaudiocopy.core.models.audio import MissingSamples
from openaudiocopy.core.models.disc import TrackKind
from openaudiocopy.core.models.units import (
    SampleFrameOffset,
    SampleFramePosition,
    SampleRange,
    SectorCount,
)
from openaudiocopy.core.writing.devices import (
    PreparedDisc,
    Progress,
    WriteProgress,
    WriteStage,
)
from openaudiocopy.devices.hardware.drive import HardwareDrive

from ..layout import discover_drive_layout


@dataclass(frozen=True, slots=True)
class WriteVerification:
    comparison: ScanResult
    missing_frames: int
    read_correction: int
    layout_matches: bool

    @property
    def matched(self) -> bool:
        return (
            self.layout_matches
            and self.missing_frames == 0
            and self.comparison.identical
        )


def _pregap_for_readback(drive: AudioDrive, cancel: CancellationToken) -> AudioDrive:
    first = drive.layout.tracks[0]
    if first.start == 0:
        return drive

    if not first.pregap_known:
        found = discover_drive_layout(
            drive, cancel, include_indices=False, track_numbers=(first.number,)
        )
        if isinstance(drive, HardwareDrive):
            drive = drive.with_layout(found.layout)
        first = drive.layout.tracks[0]

    # The authored layout is an expectation, not confirmation of what was
    # recorded. Keep the hardware reader's bounds until discovery confirms them.
    if not first.pregap_known or first.pregap_start > 0:
        raise ValueError(
            "The written disc's first-track pregap could not be confirmed "
            "through sector zero"
        )
    return drive


def verify_written_disc(
    disc: PreparedDisc,
    drive: AudioDrive,
    cancel: CancellationToken,
    progress: Progress,
    *,
    read_correction: int = 0,
    overread: bool = False,
) -> WriteVerification:
    if type(read_correction) is not int or abs(read_correction) > 999999:
        raise ValueError("Invalid read correction")
    layout = drive.layout
    plan = disc.plan
    layout_matches = (
        layout.lead_out == plan.lead_out
        and len(layout.sessions) == 1
        and len(layout.tracks) == len(plan.tracks)
        and all(
            actual.number == planned.number
            and actual.start == planned.index_one
            and actual.kind == TrackKind.AUDIO
            and actual.copy_permitted == planned.metadata.copy_permitted
            and actual.pre_emphasis == planned.metadata.pre_emphasis
            for actual, planned in zip(layout.tracks, plan.tracks, strict=False)
        )
    )
    if not layout_matches:
        raise ValueError(
            "The written disc's table of contents differs from the project"
        )
    progress(WriteProgress(WriteStage.VERIFYING))
    drive = _pregap_for_readback(drive, cancel)
    layout = drive.layout
    frames = plan.lead_out * 588
    requested = SampleRange(SampleFramePosition(0), SampleFramePosition(frames))
    missing_frames = 0

    def expected() -> Iterator[bytes]:
        with disc.pcm.open("rb") as stream:
            stream.seek(150 * 2352)
            while block := stream.read(32768):
                cancel.check()
                yield block

    with drive.open(layout.media_id, cancel=cancel) as session:
        boundary = BoundaryReader(session, requested)
        if overread:
            boundary.prepare(
                requested.shifted(SampleFrameOffset(read_correction)), cancel
            )

        def actual() -> Iterator[bytes]:
            nonlocal missing_frames
            for block in read_samples(
                boundary,
                requested,
                boundary.available,
                layout.media_id,
                SectorCount(min(32, drive.info.max_read_sectors)),
                cancel,
                correction=SampleFrameOffset(read_correction),
                missing=MissingSamples.PAD_SILENCE,
            ):
                if not block.observed:
                    missing_frames += block.frames
                yield block.pcm

        comparison = compare_pcm(
            expected(),
            actual(),
            frames,
            frames,
            CompareOptions(detect_offset=False),
            cancel,
            progress=lambda done, total: progress(
                WriteProgress(WriteStage.VERIFYING, done, total)
            ),
        )
    return WriteVerification(
        comparison, missing_frames, read_correction, layout_matches
    )
