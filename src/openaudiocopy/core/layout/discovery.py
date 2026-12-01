"""Locate on-disc index transitions without inferring gaps from TOC spacing.

Search uses the CD position-Q ordering rule: track and index numbers do not
decrease through a session. A sector without a position frame, which holds
the catalog number or an ISRC, is placed by the frames around it. Only when
such a sector lies on a transition is the index marked approximate: a pregap
then starts after that sector, a higher index at it. Corrupt or unsupported
position reports leave explicit per-track unknowns.
"""

import logging
import time
from collections import Counter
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
    UnplacedBoundary,
    WorkLimitReached,
)
from .interfaces import DiscoveryProgress as DiscoveryProgress
from .interfaces import LayoutDiscoveryResult as LayoutDiscoveryResult
from .interfaces import LayoutIssue as LayoutIssue
from .observations import PositionReader
from .subchannel import QPosition

logger = logging.getLogger(__name__)


def _probe(reader: PositionReader, low: int, high: int) -> tuple[int, QPosition]:
    """Catalog/ISRC Q at a midpoint must not defeat a position search.

    Nearby positions can divide the same search bracket as well as the
    midpoint does.
    """
    middle = (low + high) // 2
    for displacement in (0, -1, 1, -2, 2, -3, 3, -4, 4):
        address = middle + displacement
        if not low <= address < high:
            continue
        try:
            return address, reader.position(address)
        except WorkLimitReached:
            raise
        except InconclusiveLayout:
            continue
    raise InconclusiveLayout(f"No usable position Q inside sectors {low}–{high}")


def _reconfirm(reader: PositionReader, address: int) -> QPosition | None:
    """Read a sector again; None when it carries no usable position frame."""
    try:
        return reader.position(address, confirm=True)
    except WorkLimitReached:
        raise
    except InconclusiveLayout:
        return None


def _boundary(
    reader: PositionReader, low: int, high: int, ordinal: int
) -> tuple[int, bool]:
    measurements = []
    for repetition in range(reader.policy.boundary_repetitions):
        if repetition:
            reader.reset()
        measurements.append(_measure_boundary(reader, low, high, ordinal))
    return _settled_boundary(measurements, ordinal)


def _settled_boundary(
    measurements: list[tuple[int, bool]], ordinal: int
) -> tuple[int, bool]:
    """Settle the repeated measurements of one boundary.

    A sector found by most measurements wins. When they all differ, the
    latest sector is taken, as EAC's Secure setting takes the largest of its
    three. The sector is exact only if every measurement that found it was.
    """
    votes = Counter(sector for sector, _ in measurements)
    sector, count = votes.most_common(1)[0]
    if count * 2 <= len(measurements):
        sector = max(votes)
        logger.warning(
            "Track %02d INDEX %02d: repeated measurements found sectors %s; "
            "using the latest, %d",
            ordinal // 100,
            ordinal % 100,
            ", ".join(str(found) for found, _ in measurements),
            sector,
        )

    exact = all(found_exact for found, found_exact in measurements if found == sector)
    return sector, exact


def _measure_boundary(
    reader: PositionReader, low: int, high: int, ordinal: int
) -> tuple[int, bool]:
    """Find the first sector at or beyond a track/index ordinal.

    The caller knows that `high` is at or beyond the ordinal and that no
    sector below `low` is. Track and index numbers never decrease along the
    disc, so the search only has to narrow those two sides. Returns the
    sector and whether it is exact. A sector that is not exact gave no
    position: the ordinal begins at it or at the next sector, and the caller
    decides which.
    """
    lower = low
    while low < high:
        try:
            middle, position = _probe(reader, low, high)
        except WorkLimitReached:
            raise
        except InconclusiveLayout:
            # No sector left between the two sides carries a position.
            break
        if position.ordinal < ordinal:
            low = middle + 1
        else:
            high = middle

    if high - low > 1:
        raise UnplacedBoundary(low, high)
    if high - low == 1:
        # One sector on the transition gave no position. A damaged frame is
        # read again before the search settles for "within one sector".
        position = reader.reread(low)
        if position is None:
            return low, False
        if position.ordinal < ordinal:
            low = high
        else:
            high = low

    below = _reconfirm(reader, low - 1) if low > lower else None
    at = _reconfirm(reader, low)
    if (below is not None and below.ordinal >= ordinal) or (
        at is not None and at.ordinal < ordinal
    ):
        raise InconclusiveLayout("Index transition has conflicting neighbours")
    return low, True


def _confirm_start(reader: PositionReader, track: DiscTrack) -> None:
    """Check the TOC start against a position frame of INDEX 01 or later.

    Relative time counts from INDEX 01, and every frame is validated against
    it, so any such frame of the track confirms where the index begins. The
    frame need not lie on the first sector.
    """
    _, position = reader.nearest(track.start, track.end - 1, confirm=True)
    if position.track != track.number or position.index < 1:
        raise InconclusiveLayout("INDEX 01 does not match the TOC start")


def _first_pregap_start(reader: PositionReader, track: DiscTrack) -> int:
    """Return where the pregap of a session's first track begins.

    Nothing precedes that pregap in the session, so every sector before the
    track belongs to it whether or not its position frames can be read. A
    frame that says otherwise is still found by the search.
    """
    try:
        boundary, _ = _boundary(reader, 0, track.start, track.number * 100)
    except WorkLimitReached:
        raise
    except InconclusiveLayout:
        return 0
    return boundary


def discover_pregap(reader: PositionReader, track: DiscTrack) -> DiscTrack:
    """Confirm one track's pregap using the reader's validated coordinates."""
    layout = reader.session.layout
    session = layout.session_for(track)
    members = tuple(t for t in layout.tracks if layout.session_for(t) == session)
    index = members.index(track)
    _confirm_start(reader, track)
    if not index and session.number > 1:
        raise InconclusiveLayout(
            "First pregap of this session has no readable lower bound"
        )

    lower = members[index - 1].start if index else 0
    if index:
        boundary, exact = _boundary(reader, lower, track.start, track.number * 100)
    else:
        boundary, exact = _first_pregap_start(reader, track), True
    if not exact:
        # The sector at the boundary gave no position, so the pregap starts
        # at it or at the next sector. It is counted to the track that ends.
        # EAC's method A usually does so, and its B and C return the first
        # position the drive reports for the new track. When nothing is then
        # left before INDEX 01, no pregap is recorded: a track that follows
        # on without a gap is common and a one-sector pregap is not.
        boundary += 1

    indices = [TrackIndex(1, track.start), *(i for i in track.indices if i.number >= 2)]
    if boundary < track.start:
        try:
            _, position = reader.nearest(boundary, track.start - 1)
        except WorkLimitReached:
            raise
        except InconclusiveLayout:
            # A first pregap may have no readable frame at all.
            if index:
                raise
        else:
            if position.index != 0 or position.track != track.number:
                raise InconclusiveLayout("Pregap transition is not INDEX 00")
        indices.insert(0, TrackIndex(0, SectorAddress(boundary), approximate=not exact))
    # A measured pregap replaces an end that was assumed for the audio before
    # a data track.
    return replace(
        track,
        indices=tuple(indices),
        pregap_known=True,
        data_boundary_assumed=False,
    )


def _known_program_end(
    reader: PositionReader, track: DiscTrack, following: DiscTrack
) -> int:
    """Return how far a track certainly runs when the next pregap is open.

    The search for that pregap narrows to the sectors that carry no position.
    Everything before them is this track, which is enough to look for its
    higher indices.
    """
    try:
        boundary, _ = _boundary(
            reader, track.start, following.start, following.number * 100
        )
    except UnplacedBoundary as unplaced:
        return unplaced.first
    return boundary


def _indices(
    reader: PositionReader, track: DiscTrack, following: DiscTrack | None
) -> DiscTrack:
    end = track.end
    if following is not None and following.pregap_known:
        end = min(end, following.pregap_start)
    elif following is not None:
        end = _known_program_end(reader, track, following)
    if end <= track.start:
        raise InconclusiveLayout("No program area remains before the following pregap")
    _confirm_start(reader, track)
    # The last position frame of the program area names its highest index.
    last_address, last = reader.nearest(end - 1, track.start, confirm=True)
    if last.track != track.number or last.index < 1:
        raise InconclusiveLayout("Track program boundaries differ from the TOC")

    indices = [index for index in track.indices if index.number <= 1]
    if not any(index.number == 1 for index in indices):
        indices.append(TrackIndex(1, track.start))
    number = 2
    while number <= last.index:
        reader.index_number = number
        boundary, exact = _boundary(
            reader, track.start, last_address, track.number * 100 + number
        )
        _, actual = reader.nearest(boundary, last_address)
        if actual.track != track.number or actual.index < number:
            raise InconclusiveLayout("Higher index boundary belongs to another track")
        # A sector that gave no position is counted to the index that begins,
        # which is what EAC's method A usually does for a higher index.
        indices.append(
            TrackIndex(actual.index, SectorAddress(boundary), approximate=not exact)
        )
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
