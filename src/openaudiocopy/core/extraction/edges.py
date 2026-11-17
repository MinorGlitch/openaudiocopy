"""Probe only needed edge sectors, then use the ordinary reading strategy."""

from collections.abc import Callable

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import (
    DeviceError,
    DeviceErrorCode,
    EdgeReadSession,
    GroupReadSession,
    ReadBlock,
    ReadRequest,
    ReadSession,
)
from openaudiocopy.core.layout.edges import edge_regions
from openaudiocopy.core.models.disc import DiscLayout
from openaudiocopy.core.models.edges import DiscEdge, EdgeObservation, EdgeStatus
from openaudiocopy.core.models.units import (
    FRAMES_PER_SECTOR,
    SampleRange,
    SectorAddress,
    SectorCount,
    sector_position,
)

from .sequential import validate_read

EDGE_PROBE_ATTEMPTS = 3


def _probe_sector(
    source: EdgeReadSession,
    position: SectorAddress,
    cancel: CancellationToken,
    *,
    c2: bool,
) -> ReadBlock:
    for attempt in range(EDGE_PROBE_ATTEMPTS):
        cancel.check()
        try:
            return source.read_edge(position, SectorCount(1), cancel, c2=c2)
        except DeviceError as error:
            if error.code not in (DeviceErrorCode.READ_FAILED, DeviceErrorCode.TIMEOUT):
                raise
            if attempt == EDGE_PROBE_ATTEMPTS - 1:
                raise
    raise AssertionError("Edge probe must return or raise")


class BoundaryReader:
    """Opt-in view of a session; only successfully probed sectors are exposed.

    Probe audio is discarded. It establishes readability, never independent
    agreement. SecureReader must acquire and validate its own observations.
    """

    def __init__(self, source: ReadSession, available: SampleRange) -> None:
        self.source = source
        self.original = available
        self.available = available
        self.observations: list[EdgeObservation] = []

    @property
    def layout(self) -> DiscLayout:
        return self.source.layout

    def prepare(
        self,
        requested: SampleRange,
        cancel: CancellationToken,
        *,
        c2: bool = False,
    ) -> None:
        bounds = next(
            (
                SampleRange(sector_position(lo), sector_position(hi))
                for lo, hi in edge_regions(self.layout)
                if sector_position(lo) <= self.original.start
                and self.original.end <= sector_position(hi)
            ),
            self.original,
        )
        if requested.start < self.original.start and bounds.start < self.original.start:
            self._probe(
                DiscEdge.LEAD_IN,
                SampleRange(requested.start, min(requested.end, self.original.start)),
                bounds,
                cancel,
                c2=c2,
            )
        if requested.end > self.original.end and bounds.end > self.original.end:
            self._probe(
                DiscEdge.LEAD_OUT,
                SampleRange(max(requested.start, self.original.end), requested.end),
                bounds,
                cancel,
                c2=c2,
            )

    def _probe(
        self,
        edge: DiscEdge,
        needed: SampleRange,
        bounds: SampleRange,
        cancel: CancellationToken,
        *,
        c2: bool,
    ) -> None:
        leading = edge == DiscEdge.LEAD_IN
        boundary = self.original.start if leading else self.original.end
        first = boundary // FRAMES_PER_SECTOR
        if leading:
            stop = max(bounds.start, needed.start) // FRAMES_PER_SECTOR
            positions = range(first - 1, stop - 1, -1)
        else:
            end = min(bounds.end, needed.end)
            stop = (end + FRAMES_PER_SECTOR - 1) // FRAMES_PER_SECTOR
            positions = range(first, stop)

        reached = boundary
        status = EdgeStatus.READABLE
        detail = ""
        for position in positions:
            cancel.check()
            if not isinstance(self.source, EdgeReadSession):
                status, detail = (
                    EdgeStatus.UNSUPPORTED,
                    "Adapter has no edge-read command",
                )
                break
            try:
                block = _probe_sector(
                    self.source,
                    SectorAddress(position),
                    cancel,
                    c2=c2,
                )
                cancel.check()
            except DeviceError as error:
                if error.code in (
                    DeviceErrorCode.UNSUPPORTED,
                    DeviceErrorCode.OUT_OF_RANGE,
                ):
                    status = EdgeStatus.UNSUPPORTED
                elif error.code in (
                    DeviceErrorCode.READ_FAILED,
                    DeviceErrorCode.TIMEOUT,
                ):
                    status = EdgeStatus.INCONCLUSIVE
                else:
                    raise
                detail = str(error)
                break
            validate_read(
                block, SectorAddress(position), SectorCount(1), self.layout.media_id
            )
            reached = sector_position(
                SectorAddress(position if leading else position + 1)
            )

        if status == EdgeStatus.READABLE and (
            (leading and reached > needed.start)
            or (not leading and reached < needed.end)
        ):
            status, detail = (
                EdgeStatus.INCONCLUSIVE,
                "Correction exceeds the bounded edge window",
            )
        readable = None
        if reached != boundary:
            readable = SampleRange(min(reached, boundary), max(reached, boundary))
            self.available = SampleRange(
                min(self.available.start, reached),
                max(self.available.end, reached),
            )
        self.observations.append(
            EdgeObservation(edge, needed, readable, status, detail)
        )

    def read(
        self,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
        *,
        bypass_cache: bool = False,
        c2: bool = False,
    ) -> ReadBlock:
        if not (
            self.available.start <= sector_position(start)
            and sector_position(SectorAddress(start + count)) <= self.available.end
        ):
            raise DeviceError(
                DeviceErrorCode.OUT_OF_RANGE, "Read exceeds the probed audio extent"
            )
        if (
            self.original.start <= sector_position(start)
            and sector_position(SectorAddress(start + count)) <= self.original.end
        ):
            return self.source.read(
                start, count, cancel, bypass_cache=bypass_cache, c2=c2
            )
        if not isinstance(self.source, EdgeReadSession):
            raise DeviceError(
                DeviceErrorCode.UNSUPPORTED, "Adapter has no edge-read command"
            )
        return self.source.read_edge(
            start, count, cancel, bypass_cache=bypass_cache, c2=c2
        )

    @property
    def group_read_limit(self) -> int:
        return (
            self.source.group_read_limit
            if isinstance(self.source, GroupReadSession)
            else 1
        )

    def read_group(
        self,
        requests: tuple[ReadRequest, ...],
        cancel: CancellationToken,
        *,
        before_read: Callable[[int], None],
        received: Callable[[int, ReadBlock], None],
        bypass_cache: bool = False,
        c2: bool = False,
    ) -> None:
        if isinstance(self.source, GroupReadSession) and all(
            self.original.start <= sector_position(request.start)
            and sector_position(SectorAddress(request.start + request.count))
            <= self.original.end
            for request in requests
        ):
            self.source.read_group(
                requests,
                cancel,
                before_read=before_read,
                received=received,
                bypass_cache=bypass_cache,
                c2=c2,
            )
            return
        # Probed lead-in/out packets retain their existing signed read path.
        for index, request in enumerate(requests):
            cancel.check()
            before_read(index)
            block = self.read(
                request.start, request.count, cancel, bypass_cache=bypass_cache, c2=c2
            )
            received(index, block)
