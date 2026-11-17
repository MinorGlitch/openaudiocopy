"""Combine original-word coordinates under one compatibility and ownership rule."""

from array import array

import numpy as np

from openaudiocopy.core.control import CancellationToken

from .fragments import UNAVAILABLE, UNKNOWN, PairMapping
from .ordering_evidence import merge_ordering_conflicts


def _valid_sources(
    mapping: PairMapping, source_words: int, cancel: CancellationToken
) -> bool:
    cancel.check()
    positions = np.frombuffer(mapping.positions, dtype=np.intc)
    if np.any(positions < UNAVAILABLE) or np.any(positions >= source_words):
        return False
    occupied = [positions[positions >= 0]]
    for boundary, (first, count) in mapping.insertions.items():
        cancel.check()
        if (
            not 0 <= boundary <= len(positions)
            or first < 0
            or count < 0
            or first + count > source_words
        ):
            return False
        occupied.append(np.arange(first, first + count, dtype=np.intc))
    # Most maps preserve increasing source order. Strictly increasing indices
    # already prove uniqueness; disjoint reversed fragments still use the full
    # duplicate check below, including every insertion's occupied coordinates.
    used = np.concatenate(occupied)
    increasing = bool(np.all(used[1:] > used[:-1]))
    cancel.check()
    if increasing:
        return True
    used.sort()
    cancel.check()
    return not bool(np.any(used[1:] == used[:-1]))


def combine_mappings(
    current: PairMapping | None,
    addition: PairMapping,
    cancel: CancellationToken,
    *,
    source_words: int,
) -> PairMapping | None:
    """Admit first or later evidence without changing either input.

    Maps share one reference geometry. Known coordinates and insertion lengths
    cannot disagree, and every observed word belongs to at most one output slot.
    Source bounds include insertions. Disjoint reversed fragments are allowed;
    source reuse is not. None means the combined evidence is incompatible.
    """
    cancel.check()
    if source_words < 0 or not _valid_sources(addition, source_words, cancel):
        return None
    if current is None:
        return PairMapping(
            array("i", addition.positions),
            dict(addition.insertions),
            addition.discontinuities,
            addition.ambiguous,
            addition.ordering_conflicts,
        )
    if len(current.positions) != len(addition.positions) or not _valid_sources(
        current, source_words, cancel
    ):
        return None

    positions = array("i", current.positions)
    merged = np.frombuffer(positions, dtype=np.intc)
    incoming = np.frombuffer(addition.positions, dtype=np.intc)
    for first in range(0, len(positions), 1024):
        cancel.check()
        before = merged[first : first + 1024]
        after = incoming[first : first + 1024]
        if np.any((before != UNKNOWN) & (after != UNKNOWN) & (before != after)):
            return None
        np.copyto(before, after, where=before == UNKNOWN)

    insertions = dict(current.insertions)
    for boundary, insertion in addition.insertions.items():
        cancel.check()
        if boundary in insertions and insertions[boundary] != insertion:
            return None
        insertions[boundary] = insertion

    result = PairMapping(
        positions,
        insertions,
        max(current.discontinuities, addition.discontinuities),
        current.ambiguous or addition.ambiguous,
        merge_ordering_conflicts(
            current.ordering_conflicts, addition.ordering_conflicts
        ),
    )
    return result if _valid_sources(result, source_words, cancel) else None
