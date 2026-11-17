"""Confirm retrieval coordinates against a known TOC INDEX01 boundary."""

from openaudiocopy.core.models.disc import DiscTrack, TrackKind

from .interfaces import InconclusiveLayout
from .retrieval import Retrieval
from .settings import GapMethod
from .subchannel import QPosition


def _track(retrieval: Retrieval, position: QPosition) -> DiscTrack:
    track = next(
        (t for t in retrieval.session.layout.tracks if t.number == position.track), None
    )
    if track is None or track.kind != position.kind:
        raise InconclusiveLayout("Position Q track/type differs from the TOC")
    return track


def _program_position(retrieval: Retrieval, position: QPosition) -> int:
    return _track(retrieval, position).start + position.relative


def _check_timing(
    retrieval: Retrieval,
    position: QPosition,
    physical: int,
    countdowns: dict[int, int],
) -> None:
    track = _track(retrieval, position)
    if position.index == 0:
        difference = track.start - physical - position.relative
        if physical >= track.start or difference not in (0, 1):
            raise InconclusiveLayout("Calibration timing differs from the TOC")
        if countdowns.get(track.number, difference) != difference:
            raise InconclusiveLayout("Calibration countdown is inconsistent")
        countdowns[track.number] = difference
    elif (
        not track.start <= physical < track.end
        or _program_position(retrieval, position) != physical
    ):
        raise InconclusiveLayout("Calibration timing differs from the TOC")
    if retrieval.method == GapMethod.A and position.absolute != physical:
        raise InconclusiveLayout("Calibrated Q address differs from its timing")


def calibrate(retrieval: Retrieval) -> None:
    """Confirm the coordinate correction at a known INDEX01 transition.

    Relative time supplies a candidate, never a boundary by itself. Both
    sides of the TOC transition must be read and timing must agree. Without
    an addressable predecessor only a zero correction is admissible.
    """
    retrieval.calibrated = False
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


def _candidate_corrections(
    retrieval: Retrieval, samples: dict[int, QPosition]
) -> set[int]:
    candidates: set[int] | None = None
    for coordinate, position in samples.items():
        if position.track == 0xAA:
            continue
        track = _track(retrieval, position)
        if position.index == 0:
            # Both countdown conventions remain possible until INDEX 01
            # confirms one physical correction. Neither is a guessed boundary.
            physical = track.start - position.relative
            possible = {coordinate - physical, coordinate - physical + 1}
        else:
            possible = {coordinate - _program_position(retrieval, position)}
        candidates = possible if candidates is None else candidates & possible
    if candidates is None:
        raise InconclusiveLayout("No program-area positions for calibration")
    if not candidates:
        raise InconclusiveLayout("Position calibration is inconsistent")
    candidates = {value for value in candidates if abs(value) <= 290}
    if not candidates:
        raise InconclusiveLayout("Position calibration exceeds the search range")
    return candidates


def _confirm_correction(
    retrieval: Retrieval,
    anchor: DiscTrack,
    samples: dict[int, QPosition],
    correction: int,
) -> None:
    countdowns: dict[int, int] = {}
    for coordinate, position in samples.items():
        if position.track != 0xAA:
            _check_timing(retrieval, position, coordinate - correction, countdowns)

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
            position = retrieval.coordinate(coordinate, requested=requested, fresh=True)
            _check_timing(retrieval, position, physical, countdowns)
            if physical == anchor.start and (position.track, position.index) != (
                anchor.number,
                1,
            ):
                raise InconclusiveLayout("Calibration does not locate INDEX01")
            if physical < anchor.start and position.ordinal >= anchor.number * 100 + 1:
                raise InconclusiveLayout(
                    "Calibration transition has conflicting neighbours"
                )


def _measure_correction(retrieval: Retrieval, anchor: DiscTrack) -> int:
    reason = "No confirmed INDEX01 transition"
    for _ in range(retrieval.policy.attempts_per_sector):
        samples = retrieval.sample_window(anchor.start)
        try:
            candidates = _candidate_corrections(retrieval, samples)
        except InconclusiveLayout as error:
            # A stale packet can invalidate an initial window before a
            # correction exists. Retry the whole window, not selected packets.
            reason = str(error)
            continue

        confirmed = []
        for correction in sorted(candidates):
            try:
                _confirm_correction(retrieval, anchor, samples, correction)
            except InconclusiveLayout as error:
                reason = str(error)
                continue
            confirmed.append(correction)
        if not confirmed:
            continue
        if len(confirmed) > 1:
            raise InconclusiveLayout("Ambiguous calibration")
        return confirmed[0]
    raise InconclusiveLayout(reason)


def _calibrate_anchor(retrieval: Retrieval, anchor: DiscTrack) -> None:
    measurements = [
        _measure_correction(retrieval, anchor)
        for _ in range(retrieval.policy.boundary_repetitions)
    ]
    if len(set(measurements)) != 1:
        raise InconclusiveLayout("Repeated calibration measurements disagree")
    retrieval.correction = measurements[0]
    retrieval.calibrated = True
    retrieval.reset()
