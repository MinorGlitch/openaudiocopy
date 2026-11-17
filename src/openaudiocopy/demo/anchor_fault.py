"""Repeated wrong-address reads followed by a coherent competing overlap."""

from openaudiocopy.devices.virtual import FaultKind, ReadFault

ANCHOR_SHIFT_FRAMES = 4 * 588


def anchor_fault(call: int, changed_frame: int) -> ReadFault | None:
    if call <= 3:
        return ReadFault(call, FaultKind.SHIFT, shift_frames=ANCHOR_SHIFT_FRAMES)
    if call <= 5:
        # Distinct current-sector damage makes the normal reader collect enough
        # later observations to challenge the previously accepted wrong overlap.
        return ReadFault(
            call,
            FaultKind.CORRUPT,
            corrupt_frames=(changed_frame + call - 4,),
            disc_relative=True,
        )
    return None


def anchor_window_fault(
    attempts: dict[int, int], start: int, first: int
) -> ReadFault | None:
    # The first window supplies a shifted anchor; the second supplies distinct
    # damage to trigger recovery. Other windows must not consume those originals.
    for window in (0, 1):
        requested = first + window * 62
        if requested - 2 <= start <= requested:
            call = attempts.get(window, 0) + 1
            attempts[window] = call
            return anchor_fault(call + window * 3, (first + 62) * 588 + 100)
    return None
