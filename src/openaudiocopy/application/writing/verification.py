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
from openaudiocopy.core.models.disc import DiscLayout, TrackKind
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
from openaudiocopy.core.writing.model import SESSION_PREGAP, WritePlan
from openaudiocopy.devices.hardware.drive import HardwareDrive

from ..layout import discover_drive_layout


@dataclass(frozen=True, slots=True)
class WriteVerification:
    comparison: ScanResult
    missing_frames: int
    read_correction: int
    layout_matches: bool
    # Frames at the disc's edges that no read can show as written: dropped by the
    # write correction, or outside what the read correction reaches. They are
    # left out of the comparison, whose positions count from the first compared
    # frame.
    uncompared_leading_frames: int = 0
    uncompared_trailing_frames: int = 0

    @property
    def uncompared_frames(self) -> int:
        return self.uncompared_leading_frames + self.uncompared_trailing_frames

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


def _written_session_matches(layout: DiscLayout, plan: WritePlan) -> bool:
    """Whether the disc's last session holds the tracks just written."""
    if not layout.sessions:
        return False
    written = layout.sessions[-1]
    tracks = tuple(
        track
        for track in layout.tracks
        if written.first_track <= track.number <= written.last_track
    )
    return (
        written.number == plan.session.number
        and len(layout.sessions) == plan.session.number
        and written.lead_out == plan.lead_out
        and len(tracks) == len(plan.tracks)
        and all(
            actual.number == planned.number
            and actual.start == planned.index_one
            and actual.kind == TrackKind.AUDIO
            and actual.copy_permitted == planned.metadata.copy_permitted
            and actual.pre_emphasis == planned.metadata.pre_emphasis
            for actual, planned in zip(tracks, plan.tracks, strict=True)
        )
    )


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
    layout_matches = _written_session_matches(layout, plan)
    if not layout_matches:
        raise ValueError(
            "The written disc's table of contents differs from the project"
        )
    progress(WriteProgress(WriteStage.VERIFYING))
    if plan.session.first:
        drive = _pregap_for_readback(drive, cancel)
    layout = drive.layout

    # The session's audio from its first track's pregap end, which is sector
    # zero in the first session. The prepared audio starts at the pregap.
    origin = plan.session.program * 588
    start = (plan.session.program + SESSION_PREGAP) * 588
    program = SampleRange(
        SampleFramePosition(start), SampleFramePosition(plan.lead_out * 588)
    )
    frames = program.frames
    correction = SampleFrameOffset(read_correction)
    missing_frames = 0

    with drive.open(layout.media_id, cancel=cancel) as session:
        boundary = BoundaryReader(session, program)
        if overread:
            boundary.prepare(program.shifted(correction), cancel)

        # The same bounds read_samples applies: corrected positions outside the
        # readable audio cannot be observed on this drive.
        source = program.shifted(correction)
        available = boundary.available
        unread_leading = max(0, min(source.end, available.start) - source.start)
        unread_trailing = max(0, source.end - max(source.start, available.end))

        leading = max(disc.dropped.leading, unread_leading)
        trailing = max(disc.dropped.trailing, unread_trailing)
        if leading + trailing >= frames:
            raise ValueError("The sample corrections leave no written audio to compare")
        compared = SampleRange(
            SampleFramePosition(program.start + leading),
            SampleFramePosition(program.end - trailing),
        )

        def expected() -> Iterator[bytes]:
            remaining = compared.frames * 4
            with disc.pcm.open("rb") as stream:
                stream.seek((compared.start - origin) * 4)
                while remaining:
                    cancel.check()
                    block = stream.read(min(remaining, 32768))
                    if not block:
                        raise ValueError("Prepared disc audio is truncated")
                    remaining -= len(block)
                    yield block

        def actual() -> Iterator[bytes]:
            nonlocal missing_frames
            for block in read_samples(
                boundary,
                compared,
                available,
                layout.media_id,
                SectorCount(min(32, drive.info.max_read_sectors)),
                cancel,
                correction=correction,
                missing=MissingSamples.PAD_SILENCE,
            ):
                if not block.observed:
                    missing_frames += block.frames
                yield block.pcm

        comparison = compare_pcm(
            expected(),
            actual(),
            compared.frames,
            compared.frames,
            CompareOptions(detect_offset=False),
            cancel,
            progress=lambda done, total: progress(
                WriteProgress(WriteStage.VERIFYING, done, total)
            ),
        )
    return WriteVerification(
        comparison=comparison,
        missing_frames=missing_frames,
        read_correction=read_correction,
        layout_matches=layout_matches,
        uncompared_leading_frames=leading,
        uncompared_trailing_frames=trailing,
    )
