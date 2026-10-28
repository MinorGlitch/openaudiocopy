"""Confirm retrieval coordinates against a known TOC INDEX01 boundary."""

from openaudiocopy.core.models.disc import DiscTrack, TrackKind

from .contracts import InconclusiveLayout
from .retrieval import Retrieval
from .settings import GapMethod
from .subchannel import QPosition


def physical_position(retrieval: Retrieval, position: QPosition) -> int:
    track = next(
        (t for t in retrieval.session.layout.tracks if t.number == position.track), None
    )
    if track is None or track.kind != position.kind:
        raise InconclusiveLayout("Position Q track/type differs from the TOC")
    if position.index == 0:
        return track.start - position.relative
    return track.start + position.relative


def calibrate(retrieval: Retrieval) -> None:
    """Confirm the coordinate correction at a known INDEX01 transition.

    Relative time supplies a candidate, never a boundary by itself. Both
    sides of the TOC transition must be read and timing must agree. Without
    an addressable predecessor only a zero correction is admissible.
    """
    anchors = []
    fallback = []
    for track in retrieval.session.layout.tracks:
        if track.kind != TrackKind.AUDIO:
            continue
        try:
            lower, _ = retrieval.bounds(track.start)
        except InconclusiveLayout:
            continue
        if track.start > lower:
            anchors.append(track)
        else:
            fallback.append(track)

    reason = "No audio track is available for calibration"
    for anchor in (*anchors, *fallback):
        try:
            _calibrate_anchor(retrieval, anchor)
        except InconclusiveLayout as error:
            reason = str(error)
            continue
        return
    raise InconclusiveLayout(reason)


def _calibrate_anchor(retrieval: Retrieval, anchor: DiscTrack) -> None:
    measurements = []
    for _ in range(retrieval.policy.boundary_repetitions):
        samples = retrieval.sample_window(anchor.start)
        # Lead-out is a valid position report, but has no ordinary TOC track
        # whose relative time can establish the program-coordinate correction.
        candidates = {
            coordinate - physical_position(retrieval, position)
            for coordinate, position in samples.items()
            if position.track != 0xAA
        }
        if not candidates:
            raise InconclusiveLayout("No program-area positions for calibration")
        if len(candidates) != 1:
            raise InconclusiveLayout("Position calibration is inconsistent")
        correction = candidates.pop()
        if abs(correction) > 290:
            raise InconclusiveLayout("Position calibration exceeds the search range")
        lower, _ = retrieval.bounds(anchor.start)
        addresses = (
            (anchor.start - 1, anchor.start)
            if anchor.start > lower
            else (anchor.start, anchor.start + 1)
        )
        if anchor.start == lower and correction:
            raise InconclusiveLayout(
                "Nonzero calibration needs a readable INDEX01 transition"
            )
        for physical in addresses:
            coordinate = physical + correction
            requested = coordinate if retrieval.method == GapMethod.A else physical
            for _ in range(retrieval.policy.confirmations):
                position = retrieval.coordinate(
                    coordinate, requested=requested, fresh=True
                )
                if physical_position(retrieval, position) != physical:
                    raise InconclusiveLayout("Calibration timing differs from the TOC")
                if physical == anchor.start and (
                    position.track,
                    position.index,
                ) != (anchor.number, 1):
                    raise InconclusiveLayout("Calibration does not locate INDEX01")
                if (
                    physical < anchor.start
                    and position.ordinal >= anchor.number * 100 + 1
                ):
                    raise InconclusiveLayout(
                        "Calibration transition has conflicting neighbours"
                    )
                if retrieval.method == GapMethod.A and position.absolute != physical:
                    raise InconclusiveLayout(
                        "Calibrated Q address differs from its timing"
                    )
        measurements.append(correction)
    if len(set(measurements)) != 1:
        raise InconclusiveLayout("Repeated calibration measurements disagree")
    retrieval.correction = measurements[0]
    retrieval.reset()
