"""A track's output audio and canonical verification window stay independent."""

from dataclasses import dataclass

from openaudiocopy.core.models.disc import DiscTrack, TrackKind
from openaudiocopy.core.models.encoding import AudioTags
from openaudiocopy.core.models.tags import TagValues
from openaudiocopy.core.models.units import SampleFrameCount

from .audio import TrackAudioRanges


@dataclass(frozen=True, slots=True)
class PlannedTrack:
    source: DiscTrack
    title: str
    audio: TrackAudioRanges
    performer: str = ""
    composer: str = ""
    tags: TagValues = ()

    @property
    def frames(self) -> SampleFrameCount:
        return self.audio.output.frames

    def __post_init__(self) -> None:
        AudioTags(values=self.tags)
        if self.source.kind != TrackKind.AUDIO:
            raise ValueError("Only audio tracks can be extracted")
