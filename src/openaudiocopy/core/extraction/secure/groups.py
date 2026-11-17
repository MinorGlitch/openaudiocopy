"""Collect bounded forward sweeps while retaining every original packet."""

import time
from collections.abc import Callable
from dataclasses import dataclass, field

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import (
    GroupReadSession,
    ReadBlock,
    ReadRequest,
)
from openaudiocopy.core.models.units import SampleRange

from ..saved_audio import UnresolvedRead
from ..sequential import retryable_read_failure


@dataclass(slots=True)
class CollectedRead:
    source: SampleRange
    windows: tuple[ReadRequest, ...]
    packets: list[ReadBlock | None] = field(default_factory=list)
    seen: set[int] = field(default_factory=set)
    seconds: float = 0.0
    baseline_sectors: int = 0
    read_errors: int = 0
    failed_attempts: set[int] = field(default_factory=set)
    cache_failed_attempts: set[int] = field(default_factory=set)
    nonfresh_reads: int = 0
    c2_marked_frames: int = 0

    def pending(self) -> UnresolvedRead:
        return UnresolvedRead(
            source=self.source,
            attempts=len(self.packets),
            observations=tuple(packet for packet in self.packets if packet is not None),
            unresolved=(self.source,),
            recovering=False,
            cache_read_errors=len(self.cache_failed_attempts),
        )


class _StopGroup(Exception):
    pass


def collect(
    session: GroupReadSession,
    reads: tuple[CollectedRead, ...],
    cancel: CancellationToken,
    *,
    clean_reads: int,
    bypass_cache: bool,
    c2: bool,
    started: Callable[[CollectedRead, ReadRequest], None],
    finished: Callable[
        [CollectedRead, ReadRequest, ReadBlock | None, BaseException | None], bool
    ],
    clock: Callable[[], float] = time.monotonic,
) -> None:
    """Stop a sweep on trouble; unissued packets consume no retry attempts."""
    for sweep in range(clean_reads):
        requests = tuple(read.windows[sweep % len(read.windows)] for read in reads)
        active: tuple[CollectedRead, ReadRequest, float] | None = None

        def before(index: int, windows: tuple[ReadRequest, ...] = requests) -> None:
            nonlocal active
            cancel.check()
            read, request = reads[index], windows[index]
            active = read, request, clock()
            read.packets.append(None)
            started(read, request)

        def receive(index: int, packet: ReadBlock) -> None:
            nonlocal active
            assert active is not None
            read, request, began = active
            active = None
            read.seconds += max(0.0, clock() - began)
            if not finished(read, request, packet, None):
                raise _StopGroup

        try:
            session.read_group(
                requests,
                cancel,
                before_read=before,
                received=receive,
                bypass_cache=bypass_cache,
                c2=c2,
            )
            cancel.check()
        except BaseException as error:
            if active is not None:
                read, request, began = active
                read.seconds += max(0.0, clock() - began)
                finished(read, request, None, error)
            if isinstance(error, _StopGroup) or retryable_read_failure(error):
                return
            raise
