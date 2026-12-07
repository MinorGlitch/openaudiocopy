"""Extend the usable first pregap through bounded, addressed Q observations."""

import time
from collections.abc import Callable
from dataclasses import dataclass, replace

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode
from openaudiocopy.core.models.disc import DiscLayout, TrackIndex, TrackKind
from openaudiocopy.core.models.units import SectorAddress, SectorCount

from .calibration import calibrate
from .discovery import discover_pregap
from .edges import MIN_CD_LBA
from .interfaces import (
    DiscoveryPolicy,
    DiscoveryProgress,
    InconclusiveLayout,
    NoPositionFrame,
    SubchannelSession,
)
from .observations import PositionReader
from .retrieval import Retrieval
from .settings import GapMethod


@dataclass(frozen=True, slots=True)
class FirstPregapDiscovery:
    layout: DiscLayout
    reached_limit: bool
    reason: str = ""
    # False when the drive path reads no subchannel at all, so nothing before
    # the first track could be looked at.
    subchannel: bool = True


def _unconfirmed_prefix(layout: DiscLayout, reason: str) -> FirstPregapDiscovery:
    first = layout.tracks[0]
    if first.start == 0 and first.pregap_start == 0:
        # Ordinary discovery stops at zero. Its empty interval cannot establish
        # the absence of hidden audio when negative positions remain unreadable.
        first = replace(
            first,
            pregap_known=False,
            indices=tuple(index for index in first.indices if index.number != 0),
        )
        layout = replace(layout, tracks=(first, *layout.tracks[1:]))
    return FirstPregapDiscovery(layout=layout, reached_limit=False, reason=reason)


@dataclass(frozen=True, slots=True)
class _AddressedSession:
    source: SubchannelSession
    correction: int

    @property
    def layout(self) -> DiscLayout:
        return self.source.layout

    def read_subchannel(
        self, start: SectorAddress, count: SectorCount, cancel: CancellationToken
    ) -> bytes:
        return self.source.read_subchannel(
            SectorAddress(start + self.correction), count, cancel
        )


def detect_first_pregap(
    session: SubchannelSession,
    cancel: CancellationToken,
    *,
    policy: DiscoveryPolicy | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> FirstPregapDiscovery:
    """Calibrate, establish the first boundary, then probe its negative extension."""
    policy = policy or DiscoveryPolicy()
    retrieval = Retrieval(
        session, GapMethod.A, cancel, policy, clock=clock, first_pregap=True
    )
    try:
        calibrate(retrieval)
    except InconclusiveLayout:
        # Exact addressed Q can still be checked without a correction. Never
        # infer a nonzero adjustment from an incomplete calibration window.
        retrieval.correction = 0
    except DeviceError as error:
        if error.code not in (
            DeviceErrorCode.UNSUPPORTED,
            DeviceErrorCode.OUT_OF_RANGE,
        ):
            raise
        # A calibration window can cross an unreadable prefix even though
        # the positions immediately before zero are usable. Probe those exact
        # addresses without inventing a correction.
        retrieval.correction = 0

    remaining = policy.max_queries - retrieval.queries
    seconds = retrieval.deadline - clock()
    if remaining <= 0 or seconds <= 0:
        return _unconfirmed_prefix(
            session.layout, "Layout discovery reached its work limit"
        )
    return discover_first_pregap(
        _AddressedSession(session, retrieval.correction),
        cancel,
        policy=replace(policy, max_queries=remaining, timeout_seconds=seconds),
        clock=clock,
    )


def discover_first_pregap(
    session: SubchannelSession,
    cancel: CancellationToken,
    *,
    policy: DiscoveryPolicy | None = None,
    progress: Callable[[DiscoveryProgress], None] | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> FirstPregapDiscovery:
    """Keep the known pregap even when earlier positions cannot be confirmed.

    INDEX 00 through -150 establishes the supported MSF limit, not a physical
    lead-in transition. Q positions establish placement, never PCM readability.
    Negative probing uses addressed raw Q; playback cannot safely discover an
    area that has not yet been identified as audio.
    """
    cancel.check()
    layout = session.layout
    first = layout.tracks[0]
    if first.kind != TrackKind.AUDIO:
        raise ValueError("The first track must contain audio")

    reader = PositionReader(
        session, cancel, policy or DiscoveryPolicy(), progress, clock
    )
    reader.track_number = first.number
    reader.index_number = 0
    reader.stage = "Checking first-track pregap"
    if not first.pregap_known:
        try:
            first = discover_pregap(reader, first)
        except InconclusiveLayout as error:
            return _unconfirmed_prefix(layout, str(error))
        except DeviceError as error:
            if error.code not in (
                DeviceErrorCode.UNSUPPORTED,
                DeviceErrorCode.OUT_OF_RANGE,
            ):
                raise
            return _unconfirmed_prefix(layout, str(error))
        layout = replace(layout, tracks=(first, *layout.tracks[1:]))
    if first.pregap_start > 0:
        return FirstPregapDiscovery(layout, False)

    start = first.pregap_start
    reason = ""
    unconfirmed = ""
    for address in range(start - 1, MIN_CD_LBA - 1, -1):
        try:
            position = reader.position(address, confirm=True)
            if position.track != first.number or position.index != 0:
                raise InconclusiveLayout("Earlier position is not the first pregap")
        except NoPositionFrame as error:
            # A catalog-number or ISRC frame lies inside the pregap; the next
            # position frame decides whether the pregap goes on.
            unconfirmed = str(error)
            continue
        except InconclusiveLayout as error:
            reason = str(error)
            break
        except DeviceError as error:
            if error.code not in (
                DeviceErrorCode.UNSUPPORTED,
                DeviceErrorCode.OUT_OF_RANGE,
            ):
                raise
            reason = str(error)
            break
        start = SectorAddress(address)
        unconfirmed = ""

    # No position frame followed the last skipped frame before the limit.
    reason = reason or unconfirmed
    cancel.check()
    if start != first.pregap_start:
        indices = (TrackIndex(0, start),) + tuple(
            i for i in first.indices if i.number != 0
        )
        layout = replace(
            layout, tracks=(replace(first, indices=indices), *layout.tracks[1:])
        )
    if reason:
        return _unconfirmed_prefix(layout, reason)
    return FirstPregapDiscovery(layout, start == MIN_CD_LBA, reason)
