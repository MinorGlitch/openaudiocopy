"""Sources stream CD-format PCM; native and file I/O live in adapters."""

from collections.abc import Callable
from typing import Protocol

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.units import SampleRange


class PlaybackSource(Protocol):
    def stream(
        self,
        ranges: tuple[SampleRange, ...],
        cancel: CancellationToken,
        consume: Callable[[bytes], None],
    ) -> None: ...
