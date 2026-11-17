"""Locate on-disc index transitions without inferring gaps from TOC spacing.

Search uses the CD position-Q ordering rule: track and index numbers do not
decrease through a session. Exact transitions require consistent repeated Q on
both sides. Corrupt or unsupported position reports leaves explicit per-track unknowns.
"""

import time
from collections.abc import Callable
from dataclasses import replace

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.disc import DiscTrack, TrackIndex
from openaudiocopy.core.models.units import SectorAddress

from .interfaces import (
    DiscoveryPolicy,
    InconclusiveLayout,
    PositionSource,
    SubchannelSession,
)
from .interfaces import DiscoveryProgress as DiscoveryProgress
from .interfaces import LayoutDiscoveryResult as LayoutDiscoveryResult
from .interfaces import LayoutIssue as LayoutIssue
from .observations import PositionReader
from .subchannel import QPosition


def _probe(reader: PositionReader, low: int, high: int) -> tuple[int, QPosition]:
    """Catalog/ISRC Q at a midpoint must not defeat a position search.

    Nearby positions can divide the same search bracket. They cannot substitute
    for either exact transition edge, which _boundary confirms separately.
    """
    middle = (low + high) // 2
    for displacement in (0, -1, 1, -2, 2, -3, 3, -4, 4):
        address = middle + displacement
        if not low <= address < high:
            continue
        try:
            return address, reader.position(address)
        except InconclusiveLayout:
            continue
    raise InconclusiveLayout(f"No usable position Q inside sectors {low}–{high}")


def _boundary(reader: PositionReader, low: int, high: int, ordinal: int) -> int:
    measurements = []
    for repetition in range(reader.policy.boundary_repetitions):
        if repetition:
            reader.reset()
        measurements.append(_measure_boundary(reader, low, high, ordinal))
    if len(set(measurements)) != 1:
        raise InconclusiveLayout("Repeated boundary measurements disagree")
    return measurements[0]


def _measure_boundary(reader: PositionReader, low: int, high: int, ordinal: int) -> int:
    """First sector at or beyond a requested track/index ordinal, inclusive."""
    lower = low
    if reader.position(high).ordinal < ordinal:
        raise InconclusiveLayout("Requested index has no upper boundary")
    while low < high:
        middle, position = _probe(reader, low, high)
        if position.ordinal < ordinal:
            low = middle + 1
        else:
            high = middle

    reader.position(low, confirm=True)
    if low > lower and reader.position(low - 1, confirm=True).ordinal >= ordinal:
        raise InconclusiveLayout("Index transition has conflicting neighbours")
    return low


def discover_pregap(reader: PositionReader, track: DiscTrack) -> DiscTrack:
    """Confirm one track's pregap using the reader's validated coordinates."""
    layout = reader.session.layout
    session = layout.session_for(track)
    members = tuple(t for t in layout.tracks if layout.session_for(t) == session)
    index = members.index(track)
    start = reader.position(track.start, confirm=True)
    if start.track != track.number or start.index != 1:
        raise InconclusiveLayout("INDEX 01 does not match the TOC start")
    if not index and session.number > 1:
        raise InconclusiveLayout(
            "First pregap of this session has no readable lower bound"
        )

    lower = members[index - 1].start if index else 0
    boundary = _boundary(reader, lower, track.start, track.number * 100)
    indices = [TrackIndex(1, track.start), *(i for i in track.indices if i.number >= 2)]
    if boundary < track.start:
        position = reader.position(boundary)
        if position.index != 0 or position.track != track.number:
            raise InconclusiveLayout("Pregap transition is not INDEX 00")
        indices.insert(0, TrackIndex(0, SectorAddress(boundary)))
    return replace(track, indices=tuple(indices), pregap_known=True)


def _indices(
    reader: PositionReader, track: DiscTrack, following: DiscTrack | None
) -> DiscTrack:
    end = track.end
    if following is not None:
        if not following.pregap_known:
            raise InconclusiveLayout(
                "Following pregap must be resolved before higher indices"
            )
        end = min(end, following.pregap_start)
    if end <= track.start:
        raise InconclusiveLayout("No program area remains before the following pregap")
    first = reader.position(track.start, confirm=True)
    last = reader.position(end - 1, confirm=True)
    if first.track != track.number or first.index != 1 or last.track != track.number:
        raise InconclusiveLayout("Track program boundaries differ from the TOC")

    indices = [index for index in track.indices if index.number <= 1]
    if not any(index.number == 1 for index in indices):
        indices.append(TrackIndex(1, track.start))
    number = 2
    while number <= last.index:
        reader.index_number = number
        boundary = _boundary(reader, track.start, end - 1, track.number * 100 + number)
        actual = reader.position(boundary)
        if actual.track != track.number or actual.index < number:
            raise InconclusiveLayout("Higher index boundary belongs to another track")
        indices.append(TrackIndex(actual.index, SectorAddress(boundary)))
        number = actual.index + 1
    return replace(track, indices=tuple(indices), indices_complete=True)


def discover_layout(
    session: SubchannelSession,
    cancel: CancellationToken,
    progress: Callable[[DiscoveryProgress], None] | None = None,
    *,
    include_indices: bool = True,
    policy: DiscoveryPolicy | None = None,
    clock: Callable[[], float] = time.monotonic,
    source: PositionSource | None = None,
    track_numbers: tuple[int, ...] | None = None,
) -> LayoutDiscoveryResult:
    """Return a staged immutable layout. Device/media/cancellation failures escape.

    LBA zero is the first addressable position in session one. Negative lead-in
    and an unbounded first pregap of a later session are never guessed. Already
    supplied geometry is retained, allowing deterministic virtual disc layouts.
    """
    cancel.check()
    reader = PositionReader(
        session, cancel, policy or DiscoveryPolicy(), progress, clock, source
    )
    tracks = list(session.layout.tracks)
    selected = (
        set(track_numbers) if track_numbers is not None else {t.number for t in tracks}
    )
    if not selected or not selected.issubset(t.number for t in tracks):
        raise ValueError("Select existing tracks for gap discovery")
    issues: list[LayoutIssue] = []
    for index, track in enumerate(tracks):
        if track.number not in selected or track.pregap_known:
            continue
        reader.track_number, reader.stage = track.number, "Pregap"
        try:
            tracks[index] = discover_pregap(reader, track)
        except InconclusiveLayout as error:
            issues.append(LayoutIssue(track.number, str(error)))

    for index, track in enumerate(tracks):
        cancel.check()
        if (
            track.number not in selected
            or not include_indices
            or track.indices_complete
        ):
            continue
        reader.track_number, reader.stage = track.number, "Indices"
        reader.index_number = 1
        following = tracks[index + 1] if index + 1 < len(tracks) else None
        if following is not None and session.layout.session_for(
            following
        ) != session.layout.session_for(track):
            following = None
        try:
            tracks[index] = _indices(reader, track, following)
        except InconclusiveLayout as error:
            issues.append(LayoutIssue(track.number, str(error)))
    cancel.check()
    return LayoutDiscoveryResult(
        layout=replace(session.layout, tracks=tuple(tracks)), issues=tuple(issues)
    )
