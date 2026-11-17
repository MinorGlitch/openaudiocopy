"""Bounded track-control observations, independent of gap/index inference."""

from collections.abc import Callable
from dataclasses import dataclass, replace

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode
from openaudiocopy.core.models.disc import DiscLayout, TrackKind
from openaudiocopy.core.models.emphasis import Emphasis
from openaudiocopy.core.models.units import SectorAddress, SectorCount

from .interfaces import PositionSession, SubchannelSession
from .subchannel import QPosition, decode_position


@dataclass(frozen=True, slots=True)
class EmphasisDetection:
    layout: DiscLayout
    issues: tuple[str, ...] = ()


def _samples(
    session: SubchannelSession, address: int, cancel: CancellationToken
) -> tuple[QPosition, ...]:
    try:
        raw = session.read_subchannel(SectorAddress(address), SectorCount(1), cancel)
    except DeviceError as error:
        if error.code != DeviceErrorCode.UNSUPPORTED or not isinstance(
            session, PositionSession
        ):
            raise
        return session.read_position_samples(
            SectorAddress(address), SectorAddress(address + 1), cancel, play=False
        )
    position = decode_position(raw)
    return (position,) if position is not None else ()


def detect_emphasis(
    session: SubchannelSession,
    cancel: CancellationToken,
    progress: Callable[[int], None] = lambda _: None,
) -> EmphasisDetection:
    tracks = []
    issues = []
    for track in session.layout.tracks:
        cancel.check()
        if track.kind != TrackKind.AUDIO:
            tracks.append(track)
            continue
        progress(track.number)
        observations: dict[int, set[bool]] = {}
        reason = "No consistent subchannel indication"
        # Separated program positions avoid assigning INDEX 00's control to the
        # preceding track. Repeated stale responses cannot satisfy two positions.
        probes = sorted({track.start, (track.start + track.end) // 2, track.end - 1})
        for probe in probes:
            for displacement in (0, 1, -1):
                address = probe + displacement
                if not track.start <= address < track.end:
                    continue
                cancel.check()
                try:
                    positions = _samples(session, address, cancel)
                except DeviceError as error:
                    if error.code not in (
                        DeviceErrorCode.UNSUPPORTED,
                        DeviceErrorCode.READ_FAILED,
                        DeviceErrorCode.TIMEOUT,
                        DeviceErrorCode.INVALID_RESPONSE,
                    ):
                        raise
                    reason = str(error)
                    continue
                except ValueError as error:
                    reason = str(error)
                    continue
                for position in positions:
                    if (
                        position.track == track.number
                        and position.kind == TrackKind.AUDIO
                        and position.index >= 1
                        and track.start <= position.absolute < track.end
                        and abs(position.absolute - address) <= 12
                    ):
                        observations.setdefault(position.absolute, set()).add(
                            position.pre_emphasis
                        )
        values = {value for result in observations.values() for value in result}
        status = Emphasis.UNKNOWN
        if len(values) > 1:
            status = Emphasis.CONFLICT
        elif len(observations) >= 2:
            status = Emphasis.PRESENT if True in values else Emphasis.ABSENT
        if status == Emphasis.UNKNOWN:
            issues.append(f"Track {track.number:02d}: {reason}")
        measured = replace(track.emphasis, subchannel=status, checked=True)
        tracks.append(replace(track, emphasis=measured))
    cancel.check()
    return EmphasisDetection(
        replace(session.layout, tracks=tuple(tracks)), tuple(issues)
    )
