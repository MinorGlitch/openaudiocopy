"""Exact frame-agreement counts for every bounded placement of one anchor."""

from dataclasses import dataclass

from openaudiocopy.core.control import CancellationToken


@dataclass(frozen=True, slots=True)
class AnchorScores:
    # Bit j represents placing the anchor at window frame j.
    placements: int
    plausible: int
    strong: int


def _at_least(planes: list[int], threshold: int, eligible: int) -> int:
    """Compare parallel binary counters with a scalar threshold."""
    greater = 0
    equal = eligible
    for bit in range(len(planes) - 1, -1, -1):
        if threshold & (1 << bit):
            equal &= planes[bit]
        else:
            greater |= equal & planes[bit]
            equal &= ~planes[bit]
    return greater | equal


def score_anchor(
    anchor: bytes, window: bytes, cancel: CancellationToken
) -> AnchorScores:
    """Keep damaged alternatives; never require a whole anchor to match exactly.

    All complete placements are considered, with no seed or candidate truncation.
    Half-matching anchors remain plausible. Strong support requires 90% agreement.
    Confirmation must separately distinguish a strong candidate from every rival.
    """
    if not anchor or len(anchor) % 4 or len(window) % 4 or len(window) < len(anchor):
        raise ValueError("Anchor scoring needs complete stereo frames and placements")
    words = memoryview(anchor).cast("I")
    placements = (len(window) - len(anchor)) // 4 + 1
    eligible = (1 << placements) - 1

    # Store only words occurring in the anchor. A bit marks each occurrence in
    # the search window, avoiding quadratic work on silence or repeated values.
    occurrences = dict.fromkeys(words, 0)
    for index, word in enumerate(memoryview(window).cast("I")):
        if index % 512 == 0:
            cancel.check()
        if word in occurrences:
            occurrences[word] |= 1 << index

    # Each bit position is an independent match counter. Ripple-carry addition
    # updates all placements together using bounded Python integer bitsets.
    planes = [0] * len(words).bit_length()
    for index, word in enumerate(words):
        if index % 32 == 0:
            cancel.check()
        carry = (occurrences[word] >> index) & eligible
        for bit in range(len(planes)):
            if not carry:
                break
            previous = planes[bit]
            planes[bit] ^= carry
            carry &= previous

    cancel.check()
    return AnchorScores(
        placements=placements,
        plausible=_at_least(planes, (len(words) + 1) // 2, eligible),
        strong=_at_least(planes, (9 * len(words) + 9) // 10, eligible),
    )
