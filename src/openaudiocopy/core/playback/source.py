"""Sources stream CD-format PCM; native and file I/O live in adapters."""

from collections.abc import Callable
from typing import Protocol, runtime_checkable

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.emphasis import EmphasisRegion
from openaudiocopy.core.models.encoding import AudioTags
from openaudiocopy.core.models.units import SampleRange


class PlaybackSource(Protocol):
    def stream(
        self,
        ranges: tuple[SampleRange, ...],
        cancel: CancellationToken,
        consume: Callable[[bytes], None],
    ) -> None: ...


@runtime_checkable
class EmphasisPlaybackSource(Protocol):
    def emphasis_regions(
        self, cancel: CancellationToken
    ) -> tuple[EmphasisRegion, ...]: ...


@runtime_checkable
class TaggedPlaybackSource(Protocol):
    def playback_tags(self, cancel: CancellationToken) -> AudioTags:
        """Read tags on the source worker, before audio is buffered."""
        ...


@runtime_checkable
class DeferredPlaybackSource(Protocol):
    def prepare(self, cancel: CancellationToken) -> PlaybackSource:
        """Resolve a source once on the reader worker, for tags and audio together."""
        ...
