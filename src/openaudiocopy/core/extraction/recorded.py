"""Retain sequential reads without turning them into secure-read agreement."""

import time
from collections.abc import Callable

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import ReadBlock, ReadSession
from openaudiocopy.core.models.disc import DiscLayout
from openaudiocopy.core.models.units import SectorAddress, SectorCount

from .saved_audio import SavedReading
from .sequential import validate_read


class RecordedReader:
    def __init__(
        self,
        session: ReadSession,
        saved: SavedReading,
        checkpoint: Callable[[SectorAddress, SectorCount, float, bool], None],
    ) -> None:
        self.session, self.saved, self.checkpoint = session, saved, checkpoint
        self.independent = True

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
        previous = self.saved.observation(start, count, cancel)
        if previous is not None:
            pcm, fresh = previous
            self.independent &= fresh
            return ReadBlock(self.layout.media_id, start, pcm)
        started = time.monotonic()
        self.checkpoint(start, count, 0.0, True)
        self.saved.flush()
        block = self.session.read(
            start, count, cancel, bypass_cache=bypass_cache, c2=c2
        )
        validate_read(block, start, count, self.layout.media_id)
        self.independent &= block.fresh
        self.checkpoint(start, count, time.monotonic() - started, False)
        self.saved.save_observation(block, CancellationToken())
        return block
