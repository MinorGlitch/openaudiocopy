"""Disc audition uses the same validated sessions and PCM addressing as ripping."""

from collections.abc import Callable
from dataclasses import dataclass

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import AudioDrive
from openaudiocopy.core.extraction.edges import BoundaryReader
from openaudiocopy.core.extraction.samples import read_samples
from openaudiocopy.core.models.disc import TrackKind
from openaudiocopy.core.models.emphasis import EmphasisRegion
from openaudiocopy.core.models.units import (
    SampleFrameOffset,
    SampleRange,
    SectorCount,
    sector_position,
)
from openaudiocopy.core.planning.emphasis import disc_regions
from openaudiocopy.core.playback.model import Playlist


@dataclass(frozen=True, slots=True)
class DiscSource:
    drive: AudioDrive
    correction: SampleFrameOffset = SampleFrameOffset(0)
    overread: bool = False

    def emphasis_regions(self, cancel: CancellationToken) -> tuple[EmphasisRegion, ...]:
        cancel.check()
        return disc_regions(self.drive.layout)

    def stream(
        self,
        ranges: tuple[SampleRange, ...],
        cancel: CancellationToken,
        consume: Callable[[bytes], None],
    ) -> None:
        layout = self.drive.layout
        available = tuple(
            SampleRange(sector_position(start), sector_position(end))
            for start, end in layout.audio_regions()
        )
        regions = []
        for requested in ranges:
            region = next(
                (
                    r
                    for r in available
                    if r.start <= requested.start and requested.end <= r.end
                ),
                None,
            )
            if region is None:
                raise ValueError("This range crosses data or an unknown audio boundary")
            regions.append(region)

        with self.drive.open(layout.media_id, cancel=cancel) as session:
            for requested, region in zip(ranges, regions, strict=True):
                reader = session
                if self.overread:
                    boundary = BoundaryReader(session, region)
                    boundary.prepare(requested.shifted(self.correction), cancel)
                    reader, region = boundary, boundary.available
                for block in read_samples(
                    reader,
                    requested,
                    region,
                    layout.media_id,
                    SectorCount(min(16, self.drive.info.max_read_sectors)),
                    cancel,
                    correction=self.correction,
                ):
                    cancel.check()
                    consume(block.pcm)


def track_playlist(drive: AudioDrive, numbers: tuple[int, ...]) -> Playlist:
    """Preserve TOC timing, clipping only at known audio/data boundaries."""
    geometry = {
        track.number: track
        for track in drive.layout.tracks
        if track.kind == TrackKind.AUDIO
    }
    regions = drive.layout.audio_regions()
    ranges = []
    labels = []
    for number in numbers:
        track = geometry.get(number)
        if track is None:
            continue
        end = next(
            (min(track.end, hi) for lo, hi in regions if lo <= track.start < hi), None
        )
        if end is None:
            raise ValueError("Detect gaps before playing audio next to a data track")
        ranges.append(SampleRange(sector_position(track.start), sector_position(end)))
        labels.append(f"Track {number:02d}")
    return Playlist(tuple(ranges), tuple(labels))
