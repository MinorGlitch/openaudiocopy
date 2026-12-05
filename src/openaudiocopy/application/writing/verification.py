"""Compare the written program area using the ordinary corrected reading path."""

from collections.abc import Iterator
from dataclasses import dataclass

from openaudiocopy.core.comparison.model import CompareOptions, ScanResult
from openaudiocopy.core.comparison.scan import compare_pcm
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import AudioDrive, ReadBlock, ReadSession
from openaudiocopy.core.extraction.edges import BoundaryReader
from openaudiocopy.core.extraction.samples import read_samples
from openaudiocopy.core.models.audio import MissingSamples
from openaudiocopy.core.models.disc import DiscLayout, DriveInfo, TrackKind
from openaudiocopy.core.models.units import (
    SampleFrameOffset,
    SampleFramePosition,
    SampleRange,
    SectorAddress,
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

# Read-back reads the disc once. A passage that differs is read again, past
# the drive's cache, before it counts against the burn: one bad read, from dust
# or a drive still settling, is not a bad disc.
REREADS = 3
# A burn that differs over more sectors than this is judged on the first read.
MAX_REREAD_SECTORS = 750


@dataclass(frozen=True, slots=True)
class WriteVerification:
    # The first read of the whole disc, kept as it was read.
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
    # Sectors read again where the first read differed, and the frames that
    # still differed after REREADS attempts; None when nothing was read again.
    reread_sectors: int = 0
    still_differing_frames: int | None = None

    @property
    def uncompared_frames(self) -> int:
        return self.uncompared_leading_frames + self.uncompared_trailing_frames

    @property
    def matched(self) -> bool:
        return (
            self.layout_matches
            and self.missing_frames == 0
            and (self.comparison.identical or self.still_differing_frames == 0)
        )

    @property
    def matched_on_reread(self) -> bool:
        return self.matched and not self.comparison.identical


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

        reread_sectors, still_differing = 0, None
        spans = _differing_spans(comparison, compared, program, correction)
        if spans and not missing_frames:
            fresh = _FreshReads(session, drive.info, program)
            reread = BoundaryReader(fresh, program)
            block_sectors = SectorCount(min(32, drive.info.max_read_sectors))

            def read_again(span: SampleRange) -> bytes:
                fresh.clear(span.shifted(correction), cancel)
                blocks = read_samples(
                    reread,
                    span,
                    program,
                    layout.media_id,
                    block_sectors,
                    cancel,
                    correction=correction,
                    missing=MissingSamples.PAD_SILENCE,
                )
                return b"".join(block.pcm for block in blocks)

            still_differing = 0
            for span in spans:
                with disc.pcm.open("rb") as stream:
                    stream.seek((span.start - origin) * 4)
                    wanted = stream.read(span.frames * 4)
                got = b""
                for _attempt in range(REREADS):
                    got = read_again(span)
                    reread_sectors += span.frames // 588
                    if got == wanted:
                        break
                still_differing += _differing_frames(got, wanted)
    return WriteVerification(
        comparison=comparison,
        missing_frames=missing_frames,
        read_correction=read_correction,
        layout_matches=layout_matches,
        uncompared_leading_frames=leading,
        uncompared_trailing_frames=trailing,
        reread_sectors=reread_sectors,
        still_differing_frames=still_differing,
    )


def _differing_frames(got: bytes, wanted: bytes) -> int:
    return sum(got[n : n + 4] != wanted[n : n + 4] for n in range(0, len(wanted), 4))


def _differing_spans(
    comparison: ScanResult,
    compared: SampleRange,
    readable: SampleRange,
    correction: SampleFrameOffset,
) -> tuple[SampleRange, ...]:
    """The whole sectors around each difference, merged; none when there are
    too many, or when one needs audio only an edge read reaches."""
    if comparison.identical or comparison.region_count > len(comparison.regions):
        return ()
    spans: list[SampleRange] = []
    for region in comparison.regions:
        if region.first is None:
            return ()
        start = (compared.start + region.first.start) // 588 * 588
        end = -(-(compared.start + region.first.end) // 588) * 588
        span = SampleRange(
            SampleFramePosition(max(compared.start, start)),
            SampleFramePosition(min(compared.end, end)),
        )
        if spans and span.start <= spans[-1].end:
            spans[-1] = SampleRange(spans[-1].start, max(spans[-1].end, span.end))
        else:
            spans.append(span)
    if sum(span.frames for span in spans) // 588 > MAX_REREAD_SECTORS:
        return ()
    # The first read reached past the program area with edge reads; a passage
    # that needs them is judged on that read.
    for span in spans:
        source = span.shifted(correction)
        if source.start < readable.start or source.end > readable.end:
            return ()
    return tuple(spans)


class _FreshReads:
    """Reads that do not come from the drive's cache: with its cache bypass,
    or after reading enough other audio to push the passage out."""

    def __init__(
        self, session: ReadSession, info: DriveInfo, available: SampleRange
    ) -> None:
        self.session = session
        self.info = info
        self.available = available

    @property
    def layout(self) -> DiscLayout:
        return self.session.layout

    def read(
        self,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
        *,
        bypass_cache: bool = False,
        c2: bool = False,
    ) -> ReadBlock:
        del bypass_cache
        return self.session.read(
            start,
            count,
            cancel,
            bypass_cache=self.info.supports_cache_bypass,
            c2=c2,
        )

    def clear(self, passage: SampleRange, cancel: CancellationToken) -> None:
        """Before a drive without a cache bypass reads the passage again, read
        a stretch elsewhere long enough to leave the cache."""
        sweep = int(self.info.fresh_sweep_sectors)
        if self.info.supports_cache_bypass or not sweep:
            return
        first = self.available.start // 588
        last = self.available.end // 588
        middle = (passage.start + passage.end) // 2 // 588
        # The far half of the disc from the passage.
        start = first if middle - first > last - middle else last - sweep
        start = max(first, min(start, last - sweep))
        end = min(last, start + sweep)
        step = int(self.info.max_read_sectors)
        for sector in range(start, end, step):
            self.session.read(
                SectorAddress(sector), SectorCount(min(step, end - sector)), cancel
            )
