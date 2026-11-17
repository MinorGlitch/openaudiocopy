"""Retain signature alignment independently of the whole-program CRC outcome."""

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.repair.ctdb.decoder import decode, locator

from .accumulator import CTDBAccumulator
from .disc import MAX_OFFSET, STRIDE_FRAMES
from .model import CTDBComparisonOffset, CTDBEntry


def _alignment(
    signatures: tuple[tuple[int, tuple[int, ...]], ...],
    reference: tuple[int, ...],
    blocks: int,
    cancel: CancellationToken,
) -> tuple[int | None, int] | None:
    count = len(reference)
    exact = []
    for offset, observed in signatures:
        if offset % 256 == 0:
            cancel.check()
        if observed[:count] == reference:
            exact.append(offset)
            if len(exact) == 2:
                return None, 0
    if exact:
        return exact[0], 0

    # FindOffset accepts fewer errors than half the available symbols. Reuse
    # the portable decoder to check positions and every syndrome equation.
    if count < 4 or count % 2:
        return None
    best_errors = count // 2
    best: list[int] = []
    for offset, observed in signatures:
        if offset % 64 == 0:
            cancel.check()
        difference = tuple(
            left ^ right
            for left, right in zip(observed[:count], reference, strict=True)
        )
        errors = len(locator(difference)) - 1
        if not 0 < errors <= best_errors or errors == count // 2:
            continue
        if errors == best_errors and len(best) == 2:
            continue
        try:
            decode(difference, blocks, search_offset=True)
        except ValueError:
            continue
        if errors < best_errors:
            best_errors = errors
            best = []
        best.append(offset)

    if not best:
        return None
    return (best[0] if len(best) == 1 else None), best_errors


def comparison_offsets(
    audio: CTDBAccumulator,
    entries: tuple[CTDBEntry, ...],
    cancel: CancellationToken,
) -> tuple[CTDBComparisonOffset, ...]:
    if not entries:
        return ()

    signatures = []
    for offset in range(-MAX_OFFSET, MAX_OFFSET + 1):
        if offset % 256 == 0:
            cancel.check()
        if audio.complete(offset):
            signatures.append((offset, audio.syndrome(offset)))
    observed = tuple(signatures)
    blocks = audio.disc.window_end // STRIDE_FRAMES - 1
    cached: dict[tuple[int, ...], tuple[int | None, int] | None] = {}
    results = []
    for entry in entries:
        cancel.check()
        if entry.syndrome not in cached:
            cached[entry.syndrome] = _alignment(
                observed, entry.syndrome, blocks, cancel
            )
        alignment = cached[entry.syndrome]
        if alignment is not None:
            offset, errors = alignment
            results.append(CTDBComparisonOffset(entry.identifier, offset, errors))
    return tuple(results)
