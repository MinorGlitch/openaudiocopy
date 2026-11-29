"""Place damaged interiors through other original, already mapped reads."""

from array import array
from dataclasses import dataclass, replace

import numpy as np
from numpy.typing import NDArray

from openaudiocopy.core.control import CancellationToken

from .fragments import (
    SYNC_WORDS,
    UNKNOWN,
    PairMapping,
    WordRead,
    map_from_fragment,
    map_read,
)
from .mapping import combine_mappings
from .ordering_evidence import merge_ordering_conflicts, project_ordering_conflicts
from .start_alignment import locate_word_fragment
from .word_order import order_words

MAX_BRIDGES = 4
MAX_INNER_ANCHORS = 128


def _matching_run_edges(matches: NDArray[np.bool_]) -> NDArray[np.intp]:
    padded = np.empty(len(matches) + 2, dtype=np.bool_)
    padded[0] = False
    padded[-1] = False
    padded[1:-1] = matches
    return np.flatnonzero(padded[1:] != padded[:-1])


@dataclass(frozen=True, slots=True)
class BridgeMappings:
    reads: tuple[WordRead, ...]
    originals: list[PairMapping]
    offsets: list[int | None]
    maps: list[PairMapping]
    pairs: dict[int, list[tuple[int, PairMapping]]]
    ordering_conflicts: tuple[tuple[int, int], ...] = ()


def ordered_reference_prefix(
    reads: tuple[WordRead, ...],
    maps: list[PairMapping],
    required: int,
    unplaced_reads: int,
    cancel: CancellationToken,
) -> int:
    """Find the reference prefix whose original word order is already confirmed.

    Output length alone is insufficient: supported insertions or deletions can
    change its relation to the reference. Detached constant-offset bridges only
    use the prefix before any such change. This prefix authorizes new mapping,
    so it retains the source-identification minimum even for unanimous positions.
    """
    _, origins = order_words(
        reads,
        maps,
        reads[0].words,
        required,
        cancel,
        unplaced_reads=unplaced_reads,
        clean_required=required,
    )
    for index, position in enumerate(origins[0]):
        if index % 1024 == 0:
            cancel.check()
        if position != index:
            return index
    return len(origins[0])


def _matching_words(
    bridge: WordRead,
    target: WordRead,
    bridge_map: PairMapping,
    target_map: PairMapping,
    bridge_offset: int,
    target_offset: int,
    cancel: CancellationToken,
) -> tuple[int, NDArray[np.bool_], NDArray[np.bool_], NDArray[np.bool_]]:
    """Compare clean original words at the known offsets within one packet."""
    cancel.check()
    first = max(0, -bridge_offset, -target_offset)
    end = min(
        len(bridge_map.positions),
        len(target_map.positions),
        bridge.words - bridge_offset,
        target.words - target_offset,
    )
    if end - first < SYNC_WORDS:
        empty = np.empty(0, dtype=np.bool_)
        return first, empty, empty, empty

    a = slice(first + bridge_offset, end + bridge_offset)
    b = slice(first + target_offset, end + target_offset)
    unknown = np.frombuffer(target_map.positions, dtype=np.intc)[first:end] == UNKNOWN
    matches = (
        np.frombuffer(bridge.pcm, dtype="<u2")[a]
        == np.frombuffer(target.pcm, dtype="<u2")[b]
    )
    matches &= np.frombuffer(bridge.flags, dtype=np.uint8)[a] == 0
    matches &= np.frombuffer(target.flags, dtype=np.uint8)[b] == 0
    known = np.frombuffer(bridge_map.positions, dtype=np.intc)[first:end] == (
        np.arange(first, end, dtype=np.intc) + bridge_offset
    )
    cancel.check()
    return first, matches, unknown, known


def _inner_fragments(
    bridge: WordRead,
    target: WordRead,
    bridge_map: PairMapping,
    target_map: PairMapping,
    bridge_offset: int,
    target_offset: int,
    cancel: CancellationToken,
) -> list[int] | None:
    """Find bounded clean runs inside originally unmapped target intervals.

    Offsets schedule searches only. Each candidate still needs unique placement
    in both originals and a start within the independently ordered prefix.
    """
    first, matches, unknown, known = _matching_words(
        bridge, target, bridge_map, target_map, bridge_offset, target_offset, cancel
    )
    matches &= unknown & known
    edges = _matching_run_edges(matches)
    candidates = []
    for start, end in zip(edges[::2], edges[1::2], strict=True):
        cancel.check()
        if end - start < SYNC_WORDS:
            continue
        candidates.append(first + int(start))
        last = first + int(end) - SYNC_WORDS
        if last != candidates[-1]:
            candidates.append(last)
        if len(candidates) > MAX_INNER_ANCHORS:
            return None
    cancel.check()
    return candidates


def _extend_pair(
    bridge: WordRead,
    target: WordRead,
    bridge_map: PairMapping,
    target_map: PairMapping,
    pair: PairMapping,
    bridge_offset: int,
    target_offset: int,
    cancel: CancellationToken,
    *,
    ordered_prefix: int,
) -> PairMapping:
    """Try independent internal starts without changing the established offset."""
    if UNKNOWN not in pair.positions:
        return pair
    expected_offset = target_offset - bridge_offset
    if _offset(pair, cancel) != expected_offset:
        return pair

    fragments = _inner_fragments(
        bridge, target, bridge_map, target_map, bridge_offset, target_offset, cancel
    )
    if not fragments:
        return pair

    candidates = []
    for coordinate in fragments:
        cancel.check()
        a, b = coordinate + bridge_offset, coordinate + target_offset
        key = bridge.pcm[a * 2 : (a + SYNC_WORDS) * 2]
        if locate_word_fragment(bridge, key, a, cancel) != a:
            continue
        position = locate_word_fragment(target, key, b, cancel)
        if position is None:
            continue
        if position != b or any(
            old != UNKNOWN and old != new
            for old, new in zip(
                pair.positions[a : a + SYNC_WORDS],
                range(b, b + SYNC_WORDS),
                strict=True,
            )
        ):
            return replace(
                pair,
                ordering_conflicts=merge_ordering_conflicts(
                    pair.ordering_conflicts, ((0, bridge.words),)
                ),
            )
        if (
            coordinate + SYNC_WORDS <= ordered_prefix
            and UNKNOWN in pair.positions[a : a + SYNC_WORDS]
        ):
            candidates.append((a, b))

    retained = pair
    conflicts = pair.ordering_conflicts
    for a, b in candidates:
        cancel.check()
        # Seeds were qualified against the frozen original maps and ordered
        # prefix. Even a now-covered seed may reveal a later contradiction.
        addition = map_from_fragment(bridge, target, a, b, cancel)
        conflicts = merge_ordering_conflicts(conflicts, addition.ordering_conflicts)
        if conflicts != retained.ordering_conflicts:
            retained = replace(retained, ordering_conflicts=conflicts)
        # A detached fragment must not introduce an unrepresented sample slip.
        if _offset(addition, cancel) != expected_offset:
            continue
        combined = combine_mappings(
            retained, addition, cancel, source_words=target.words
        )
        if combined is None:
            return replace(
                pair,
                ordering_conflicts=merge_ordering_conflicts(
                    conflicts, ((0, bridge.words),)
                ),
            )
        if _offset(combined, cancel) == expected_offset:
            retained = combined
    return retained


def _offset(mapping: PairMapping, cancel: CancellationToken) -> int | None:
    """Only compose substitutions, never infer a path through a sample slip."""
    if mapping.discontinuities or any(
        boundary != len(mapping.positions) for boundary in mapping.insertions
    ):
        return None
    values = np.frombuffer(mapping.positions, dtype=np.intc)
    result = None
    for first in range(0, len(values), 4096):
        cancel.check()
        chunk = values[first : first + 4096]
        indices = np.flatnonzero(chunk >= 0)
        if not len(indices):
            continue
        differences = chunk[indices] - (indices + first)
        if result is None:
            result = int(differences[0])
        if np.any(differences != result):
            return None
    cancel.check()
    # A longer original packet can continue beyond the reference's end. Those
    # words are outside this map and cannot be composed into its positions.
    if mapping.insertions and (
        result is None
        or any(
            position != boundary + result or count <= 0
            for boundary, (position, count) in mapping.insertions.items()
        )
    ):
        return None
    return result


def _shared_fragment_score(
    bridge: WordRead,
    target: WordRead,
    bridge_map: PairMapping,
    target_map: PairMapping,
    bridge_offset: int,
    target_offset: int,
    cancel: CancellationToken,
) -> int:
    """Rank complete runs at every word alignment without establishing placement."""
    _, matches, unknown, known = _matching_words(
        bridge, target, bridge_map, target_map, bridge_offset, target_offset, cancel
    )
    positions = np.flatnonzero(matches & unknown & known)
    if not len(positions):
        cancel.check()
        return 0
    edges = _matching_run_edges(matches)
    starts, ends = edges[::2], edges[1::2]
    lengths = ends - starts
    # A raw matching run can connect a useful known coordinate across an
    # unmapped bridge interior. Ranking schedules the ordinary pair comparison;
    # composition still copies only the bridge's original known positions.
    long_runs = lengths >= SYNC_WORDS
    starts, ends, lengths = starts[long_runs], ends[long_runs], lengths[long_runs]
    # Locate the first useful word in each run. A packet-wide cumulative sum
    # repeats much more work for every candidate pair and template.
    indices = np.searchsorted(positions, starts)
    in_bounds = indices < len(positions)
    useful = positions[indices[in_bounds]] < ends[in_bounds]
    cancel.check()
    return int(np.sum(lengths[in_bounds][useful] // SYNC_WORDS))


def _rank_bridges(
    target: int,
    reads: tuple[WordRead, ...],
    maps: list[PairMapping],
    offsets: list[int | None],
    cancel: CancellationToken,
) -> list[int]:
    offset = offsets[target]
    assert offset is not None
    scores = []
    paths: set[tuple[bytes, bytes, bytes, tuple[tuple[int, tuple[int, int]], ...]]] = (
        set()
    )
    for index, (read, mapping) in enumerate(zip(reads, maps, strict=True)):
        cancel.check()
        bridge_offset = offsets[index]
        if index in (0, target) or bridge_offset is None:
            continue
        path = (
            read.pcm,
            read.flags,
            mapping.positions.tobytes(),
            tuple(sorted(mapping.insertions.items())),
        )
        if path in paths:
            continue
        paths.add(path)
        score = _shared_fragment_score(
            read, reads[target], mapping, maps[target], bridge_offset, offset, cancel
        )
        if score:
            scores.append((index, score))

    # Ranking only schedules pairwise searches. It supplies no coordinates or
    # votes. Include the mapped positions so tied paths do not depend on which
    # acquisition was listed first.
    scores.sort(
        key=lambda item: (
            -item[1],
            reads[item[0]].pcm,
            reads[item[0]].flags,
            maps[item[0]].positions,
            tuple(sorted(maps[item[0]].insertions.items())),
        )
    )
    # Identical mapping paths need only one score and search. All acquisitions
    # remain separate observations in the final vote, including these duplicates.
    return [index for index, _ in scores]


def _compose(
    bridge: PairMapping,
    pair: PairMapping,
    cancel: CancellationToken,
) -> PairMapping:
    source = np.frombuffer(bridge.positions, dtype=np.intc)
    following = np.frombuffer(pair.positions, dtype=np.intc)
    result = np.full(len(source), UNKNOWN, dtype=np.intc)
    for first in range(0, len(source), 4096):
        cancel.check()
        chunk = source[first : first + 4096]
        indices = np.flatnonzero((chunk >= 0) & (chunk < len(following)))
        positions = following[chunk[indices]]
        valid = positions >= 0
        result[first + indices[valid]] = positions[valid]
    cancel.check()
    positions = array("i")
    positions.frombytes(result.tobytes())
    return PairMapping(
        positions,
        {},
        0,
        True,
        merge_ordering_conflicts(
            bridge.ordering_conflicts,
            project_ordering_conflicts(
                bridge.positions, pair.ordering_conflicts, len(bridge.positions), cancel
            ),
        ),
    )


def prepare_bridges(
    reads: tuple[WordRead, ...],
    maps: list[PairMapping],
    cancel: CancellationToken,
) -> BridgeMappings:
    """Search from original packet starts through at most four other reads.

    Both sides use the same bounded, clean-fragment mapper. Only unchanged
    word order is composed. Original maps remain frozen: a newly placed region
    cannot place another read. Conflicting paths leave the original map intact.
    Original observations and the final whole-frame majority stay unchanged.
    """
    ordering_conflicts = merge_ordering_conflicts(
        *(mapping.ordering_conflicts for mapping in maps)
    )
    if not any(UNKNOWN in mapping.positions for mapping in maps):
        return BridgeMappings(reads, maps, [], maps, {}, ordering_conflicts)

    offsets = [_offset(mapping, cancel) for mapping in maps]
    result = list(maps)
    searches: dict[int, list[tuple[int, PairMapping]]] = {}
    for index, original in enumerate(maps):
        cancel.check()
        if offsets[index] is None or UNKNOWN not in original.positions:
            continue
        merged = original
        pairs = []
        conflicting = False
        attempted: set[int] = set()
        initial_ranking = _rank_bridges(index, reads, maps, offsets, cancel)
        ranked = initial_ranking
        holes = np.frombuffer(original.positions, dtype=np.intc) == UNKNOWN
        for _ in range(MAX_BRIDGES):
            cancel.check()
            # Only the target's unknown coordinates affect its new scores.
            # The bridge originals and their offsets stay frozen.
            if merged is not original:
                remaining = np.frombuffer(merged.positions, dtype=np.intc) == UNKNOWN
                if not np.array_equal(remaining, holes):
                    holes = remaining
                    ranked = []
                    if holes.any():
                        ranking_maps = list(maps)
                        ranking_maps[index] = merged
                        ranked = _rank_bridges(
                            index, reads, ranking_maps, offsets, cancel
                        )
            # A complete first path does not silence the other originally
            # eligible comparisons: they can still expose conflicting positions.
            bridge = next(
                (item for item in (*ranked, *initial_ranking) if item not in attempted),
                None,
            )
            if bridge is None:
                break
            attempted.add(bridge)

            pair = map_read(reads[bridge], reads[index], cancel)
            ordering_conflicts = merge_ordering_conflicts(
                ordering_conflicts,
                project_ordering_conflicts(
                    maps[bridge].positions,
                    pair.ordering_conflicts,
                    len(maps[bridge].positions),
                    cancel,
                ),
            )
            if _offset(pair, cancel) is None:
                continue
            pairs.append((bridge, pair))
            candidate = _compose(maps[bridge], pair, cancel)
            combined = combine_mappings(
                merged, candidate, cancel, source_words=reads[index].words
            )
            if combined is None:
                ordering_conflicts = merge_ordering_conflicts(
                    ordering_conflicts, ((0, len(original.positions)),)
                )
                conflicting = True
                merged = original
                break
            merged = combined

        result[index] = merged
        if not conflicting and UNKNOWN in merged.positions and pairs:
            searches[index] = pairs
    return BridgeMappings(reads, maps, offsets, result, searches, ordering_conflicts)


def extend_bridges(
    prepared: BridgeMappings,
    ordered_prefix: int,
    cancel: CancellationToken,
) -> list[PairMapping]:
    """Start internal comparisons only within independently established ordering.

    A detached suffix with the same offset can conceal an omission in both
    packets. It cannot establish its own order or authorize another extension.
    Pair searches and original maps remain those from the preparation phase.
    """
    if ordered_prefix < SYNC_WORDS or not prepared.pairs:
        return prepared.maps

    result = list(prepared.maps)
    changed = False
    reads, maps, offsets = prepared.reads, prepared.originals, prepared.offsets
    for index, pairs in prepared.pairs.items():
        cancel.check()
        original = maps[index]
        merged = prepared.maps[index]
        for bridge, pair in pairs:
            bridge_offset, target_offset = offsets[bridge], offsets[index]
            assert bridge_offset is not None and target_offset is not None
            extended = _extend_pair(
                reads[bridge],
                reads[index],
                maps[bridge],
                original,
                pair,
                bridge_offset,
                target_offset,
                cancel,
                ordered_prefix=ordered_prefix,
            )
            if extended is pair:
                continue
            candidate = _compose(maps[bridge], extended, cancel)
            combined = combine_mappings(
                merged, candidate, cancel, source_words=reads[index].words
            )
            if combined is None:
                merged = replace(
                    original,
                    ordering_conflicts=merge_ordering_conflicts(
                        merged.ordering_conflicts,
                        candidate.ordering_conflicts,
                        ((0, len(original.positions)),),
                    ),
                )
                break
            merged = combined
        result[index] = merged
        changed |= (
            merged.positions != prepared.maps[index].positions
            or merged.ordering_conflicts != prepared.maps[index].ordering_conflicts
        )
    return result if changed else prepared.maps


def bridge_partial_maps(
    reads: tuple[WordRead, ...],
    maps: list[PairMapping],
    cancel: CancellationToken,
) -> list[PairMapping]:
    """Refine already aligned originals without additional block placement."""
    prepared = prepare_bridges(reads, maps, cancel)
    if not prepared.pairs:
        return prepared.maps
    prefix = ordered_reference_prefix(reads, prepared.maps, 6, 0, cancel)
    return extend_bridges(prepared, prefix, cancel)
