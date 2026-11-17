"""Bounded offset observations, with damaged and repeated alternatives preserved."""

from collections.abc import Callable

from openaudiocopy.core.control import CancellationToken

from .anchor_scores import score_anchor
from .model import CompareOptions, OffsetAnalysis, OffsetStatus
from .offset_matches import confirm_offset, positioned_matches

type ReadWindow = Callable[[int, int], bytes]


def _informative(pcm: bytes) -> bool:
    # Reject constant and short-period anchors, including nonzero repeated audio.
    prefix = pcm[: min(32 * 4, len(pcm) // 2)]
    position = pcm.find(prefix, 4)
    while 0 < position <= len(pcm) // 2:
        if position % 4 == 0 and pcm[:-position] == pcm[position:]:
            return False
        position = pcm.find(prefix, position + 1)
    return True


def _positions(
    frames: int, other_frames: int, options: CompareOptions
) -> tuple[int, ...]:
    # Beyond this point no allowed shift can place a complete anchor in both files.
    end = min(frames, other_frames + options.max_offset) - options.anchor_frames
    return tuple(
        dict.fromkeys(i * end // (options.probes - 1) for i in range(options.probes))
    )


def detect_offset(
    first_frames: int,
    second_frames: int,
    read_first: ReadWindow,
    read_second: ReadWindow,
    options: CompareOptions,
    cancel: CancellationToken,
    progress: Callable[[int, int], None] = lambda *_: None,
) -> OffsetAnalysis:
    if not options.detect_offset:
        return OffsetAnalysis(OffsetStatus.DISABLED)
    length = options.anchor_frames
    if min(first_frames, second_frames) < length * 2:
        return OffsetAnalysis(
            OffsetStatus.INCONCLUSIVE,
            reason="Too little audio to determine an offset.",
        )

    window_matches = []
    probes = (
        (
            1,
            read_first,
            read_second,
            second_frames,
            _positions(first_frames, second_frames, options),
        ),
        (
            -1,
            read_second,
            read_first,
            first_frames,
            _positions(second_frames, first_frames, options),
        ),
    )
    total = sum(len(positions) for *_, positions in probes)
    done = 0
    for direction, read_anchor, read_window, other_frames, positions in probes:
        for position in positions:
            cancel.check()
            anchor = read_anchor(position, length)
            if len(anchor) != length * 4:
                raise ValueError("Offset probe returned an incomplete anchor")
            start = max(0, position - options.max_offset)
            end = min(other_frames, position + options.max_offset + length)
            if end - start >= length and _informative(anchor):
                window = read_window(start, end - start)
                if len(window) != (end - start) * 4:
                    raise ValueError(
                        "Offset probe returned an incomplete search window"
                    )
                scores = score_anchor(anchor, window, cancel)
                window_matches.append(
                    positioned_matches(
                        scores,
                        position=position,
                        window_start=start,
                        direction=direction,
                        limit=options.max_offset,
                    )
                )
            done += 1
            progress(done, total)

    return confirm_offset(window_matches, options.max_offset, length, cancel)
