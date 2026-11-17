"""Track emphasis at the actual source positions used by temporal effects."""

from bisect import bisect_right

import numpy as np

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.emphasis import (
    Emphasis,
    EmphasisRegion,
    select_regions,
)
from openaudiocopy.core.models.units import SampleRange

from .blend_emphasis import combined_status
from .delays import Echo, Flanger, Phaser, Reverb, flanger_displacement
from .smoothing import Smooth

type TemporalEffect = Echo | Flanger | Phaser | Reverb | Smooth


def temporal_emphasis(
    regions: tuple[EmphasisRegion, ...],
    selected: SampleRange,
    effect: TemporalEffect,
    cancel: CancellationToken,
) -> tuple[EmphasisRegion, ...]:
    if not regions:
        return ()
    if isinstance(effect, Flanger) and effect.gain_percent and effect.delay_frames:
        return _flanger_emphasis(regions, selected, effect, cancel)
    offsets = {0}
    if isinstance(effect, (Echo, Phaser)) and effect.gain_percent:
        offsets.add(-effect.delay_frames)
    elif isinstance(effect, Reverb):
        offsets.update(
            -delay
            for delay, gain in zip(
                effect.delays_frames, effect.gains_percent, strict=True
            )
            if gain
        )
    elif isinstance(effect, Smooth):
        offsets.update((-2, -1, 1, 2))
    if offsets == {0}:
        return select_regions(regions, selected.start, selected.end)

    boundaries: set[int] = {selected.start, selected.end}
    for offset in offsets:
        for edge in (0, *(r.end for r in regions)):
            shifted = edge - offset
            if selected.start < shifted < selected.end:
                boundaries.add(shifted)
    ends = [r.end for r in regions]
    points = sorted(boundaries)
    result: list[EmphasisRegion] = []
    for first, end in zip(points, points[1:], strict=False):
        cancel.check()
        states = {
            regions[bisect_right(ends, first + offset)].status
            for offset in offsets
            if 0 <= first + offset < ends[-1]
        }
        _append(
            result,
            first - selected.start,
            end - selected.start,
            combined_status(states),
        )
    return tuple(result)


def _append(
    result: list[EmphasisRegion], first: int, end: int, status: Emphasis
) -> None:
    if result and result[-1].status == status:
        previous = result.pop()
        result.append(EmphasisRegion(previous.start, end, status))
    else:
        result.append(EmphasisRegion(first, end, status))
    if len(result) > 4096:
        raise ValueError(
            "This edit creates too many pre-emphasis intervals. "
            "Use a corrected copy before editing."
        )


def _flanger_emphasis(
    regions: tuple[EmphasisRegion, ...],
    selected: SampleRange,
    effect: Flanger,
    cancel: CancellationToken,
) -> tuple[EmphasisRegion, ...]:
    ends = [r.end for r in regions]
    # Only intervals within one maximum delay of a state change need per-frame
    # positions. Long passages with one state are handled without scanning PCM.
    boundaries: set[int] = {selected.start, selected.end}
    for edge in (0, *ends):
        for shifted in (edge, edge + effect.delay_frames):
            if selected.start < shifted < selected.end:
                boundaries.add(shifted)
    points = sorted(boundaries)
    statuses = tuple(Emphasis)
    codes = np.array([statuses.index(r.status) for r in regions])
    combined = np.array(
        [[statuses.index(combined_status({a, b})) for b in statuses] for a in statuses]
    )
    result: list[EmphasisRegion] = []
    for first, end in zip(points, points[1:], strict=False):
        cancel.check()
        original_index = bisect_right(ends, first)
        history_index = bisect_right(ends, max(0, first - effect.delay_frames))
        if history_index == original_index:
            _append(
                result,
                first - selected.start,
                end - selected.start,
                regions[original_index].status,
            )
            continue
        for start in range(first, end, 16_384):
            cancel.check()
            count = min(16_384, end - start)
            positions = np.arange(start, start + count)
            history = (
                positions
                - effect.delay_frames
                + flanger_displacement(start, count, selected.start, effect)
            )
            current_codes = codes[np.searchsorted(ends, positions, side="right")]
            previous_codes = codes[
                np.searchsorted(ends, np.maximum(history, 0), side="right")
            ]
            values = combined[current_codes, previous_codes]
            values[history < 0] = current_codes[history < 0]
            changes = np.concatenate(
                ([0], np.flatnonzero(np.diff(values)) + 1, [count])
            )
            for left, right in zip(changes, changes[1:], strict=False):
                _append(
                    result,
                    start + int(left) - selected.start,
                    start + int(right) - selected.start,
                    statuses[int(values[left])],
                )
    return tuple(result)
