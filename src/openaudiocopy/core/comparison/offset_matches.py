"""Confirm offsets using independent observations on shared, available audio."""

from dataclasses import dataclass

from openaudiocopy.core.control import CancellationToken

from .anchor_scores import AnchorScores
from .model import OffsetAnalysis, OffsetStatus


@dataclass(frozen=True, slots=True)
class OffsetWindowMatches:
    # Bit offset + limit identifies the same signed offset in every observation.
    position: int
    direction: int
    eligible: int
    plausible: int
    strong: int

    def first_position(self, offset: int) -> int:
        return self.position if self.direction == 1 else self.position - offset


def positioned_matches(
    scores: AnchorScores,
    *,
    position: int,
    window_start: int,
    direction: int,
    limit: int,
) -> OffsetWindowMatches:
    plausible, strong = scores.plausible, scores.strong
    if direction == 1:
        base = window_start - position + limit
    else:
        # Reverse local placement order so B-anchored observations use B-A too.
        width = scores.placements
        plausible = int(f"{plausible:0{width}b}"[::-1], 2)
        strong = int(f"{strong:0{width}b}"[::-1], 2)
        base = position - window_start + limit - width + 1
    return OffsetWindowMatches(
        position=position,
        direction=direction,
        eligible=((1 << scores.placements) - 1) << base,
        plausible=plausible << base,
        strong=strong << base,
    )


def _independent(starts: list[int], length: int) -> int:
    count, previous = 0, -length
    for start in sorted(set(starts)):
        if start - previous >= length:
            count += 1
            previous = start
    return count


def _distinguishes(
    observations: list[OffsetWindowMatches],
    offset: int,
    others: int,
    length: int,
) -> bool:
    # Missing edge samples say nothing about an alternative. A rival is ruled out
    # only where it is fully observable and agrees on less than half the frames.
    distinctions = [
        (item.first_position(offset), item.eligible & ~item.plausible & others)
        for item in observations
    ]
    covered = 0
    for _, rivals in distinctions:
        covered |= rivals
    if covered != others:
        return False

    ruled_out = 0
    for index, (first, rivals) in enumerate(distinctions):
        for second, other_rivals in distinctions[index + 1 :]:
            if abs(first - second) >= length:
                ruled_out |= rivals & other_rivals
        if ruled_out == others:
            return True
    return False


def confirm_offset(
    window_matches: list[OffsetWindowMatches],
    limit: int,
    length: int,
    cancel: CancellationToken,
) -> OffsetAnalysis:
    candidates = 0
    strong = 0
    for item in window_matches:
        candidates |= item.plausible
        strong |= item.strong

    accepted = []
    while strong:
        cancel.check()
        bit = strong & -strong
        strong ^= bit
        offset = bit.bit_length() - 1 - limit
        observations = [item for item in window_matches if item.strong & bit]
        support = _independent(
            [item.first_position(offset) for item in observations],
            length,
        )
        if support >= 2 and _distinguishes(
            observations,
            offset,
            candidates ^ bit,
            length,
        ):
            accepted.append((offset, support))
            if len(accepted) > 1:
                break

    cancel.check()
    if len(accepted) == 1:
        offset, support = accepted[0]
        return OffsetAnalysis(
            OffsetStatus.FOUND,
            offset,
            support,
            candidates.bit_count(),
        )
    if accepted:
        reason = "Different sections match at different offsets."
    elif candidates.bit_count() > 1:
        reason = "Several alignments remain plausible."
    else:
        reason = "Insufficient distinctive audio."
    return OffsetAnalysis(
        OffsetStatus.INCONCLUSIVE,
        candidates=candidates.bit_count(),
        reason=reason,
    )
