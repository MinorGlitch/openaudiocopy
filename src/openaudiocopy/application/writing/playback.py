"""Play a disc layout as it will be written: generated silence and source audio.

Playback addresses are sample frames from the start of the disc's 150-sector
prefix, so sector S of the plan begins at frame (S + 150) * 588.
"""

from collections.abc import Callable

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.units import SampleFramePosition, SampleRange
from openaudiocopy.core.playback.model import Playlist
from openaudiocopy.core.writing.model import WritePlan, plan_disc

from .project import OpenProject

SILENCE_BLOCK_FRAMES = 16384


def disc_frame(sector: int) -> int:
    """The playback address of a plan sector."""
    return (sector + 150) * 588


def plan_sector(frame: int) -> int:
    """The plan sector holding a playback address."""
    return frame // 588 - 150


class LayoutPlayback:
    """A playback source and playlist for the layout being edited."""

    def __init__(self, opened: OpenProject) -> None:
        self.plan: WritePlan = plan_disc(opened.project)
        self.sources = {source.name: source for source in opened.sources}

        # Track 01 starts at its pregap; the disc's two-second prefix is not
        # part of any track and is never played.
        self.playlist = Playlist(
            ranges=tuple(
                SampleRange(
                    SampleFramePosition(disc_frame(max(track.start, 0))),
                    SampleFramePosition(disc_frame(track.end)),
                )
                for track in self.plan.tracks
            ),
            labels=tuple(f"Track {track.number:02d}" for track in self.plan.tracks),
        )

    def position(self, sector: int) -> int:
        """The playlist position of a plan sector, clamped to the tracks."""
        address = disc_frame(sector)
        position = 0
        for region in self.playlist.ranges:
            if address < region.end:
                return position + max(0, address - region.start)
            position += region.frames
        return max(0, position - 1)

    def stream(
        self,
        ranges: tuple[SampleRange, ...],
        cancel: CancellationToken,
        consume: Callable[[bytes], None],
    ) -> None:
        for requested in ranges:
            cursor = 0
            for track in self.plan.tracks:
                for piece in track.audio:
                    start = max(requested.start, cursor)
                    end = min(requested.end, cursor + piece.frames)
                    if start < end:
                        self._piece(
                            piece.source,
                            piece.start + start - cursor,
                            end - start,
                            cancel,
                            consume,
                        )
                    cursor += piece.frames
                    if cursor >= requested.end:
                        break
                if cursor >= requested.end:
                    break

    def _piece(
        self,
        source: str | None,
        start: int,
        frames: int,
        cancel: CancellationToken,
        consume: Callable[[bytes], None],
    ) -> None:
        if source is not None:
            self.sources[source].stream_range(start, frames, cancel, consume)
            return

        while frames:
            cancel.check()
            block = min(frames, SILENCE_BLOCK_FRAMES)
            consume(bytes(block * 4))
            frames -= block
