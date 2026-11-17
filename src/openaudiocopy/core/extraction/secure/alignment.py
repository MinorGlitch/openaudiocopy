"""Align clean overlap fragments at one offset; reject conflicting alignments."""

from dataclasses import dataclass, field

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import ReadBlock
from openaudiocopy.core.models.units import (
    FRAME_BYTES,
    SampleFramePosition,
    SampleRange,
    sector_position,
)

FRAGMENT_FRAMES = 64


@dataclass(frozen=True, slots=True)
class Anchor:
    start: SampleFramePosition
    pcm: bytes


@dataclass(frozen=True, slots=True)
class Candidate:
    pcm: bytes
    c2: bytes | None = None
    shift: int = 0
    partial_overlap: bool = False
    has_c2: bool = field(init=False)

    def __post_init__(self) -> None:
        if self.c2 is not None and not isinstance(self.c2, bytes):
            raise ValueError("Candidate C2 flags must be immutable bytes")
        object.__setattr__(
            self,
            "has_c2",
            self.c2 is not None and self.c2.count(0) != len(self.c2),
        )


def displaced_overlap(
    block: ReadBlock,
    anchor: Anchor | None,
    cancel: CancellationToken,
) -> bool:
    """Detect a positively located overlap contradicting the requested address.

    Search only this original packet. This wider check rejects nominal placement;
    it does not align or deliver audio beyond the ordinary recovery search bound.
    Missing, damaged, flagged or repeated overlap cannot establish displacement.
    """
    if anchor is None or len(anchor.pcm) < FRAGMENT_FRAMES * FRAME_BYTES:
        return False

    key = anchor.pcm
    nominal = (anchor.start - sector_position(block.start)) * FRAME_BYTES
    if nominal < 0 or nominal + len(key) > len(block.pcm):
        return False
    if block.pcm[nominal : nominal + len(key)] == key:
        return False
    if key == key[:FRAME_BYTES] * (len(key) // FRAME_BYTES):
        return False

    found: int | None = None
    cursor = 0
    while cursor <= len(block.pcm) - len(key):
        cancel.check()
        position = block.pcm.find(key, cursor)
        if position < 0:
            break
        cursor = position + 1
        if position % 2:
            continue
        # Keep flagged alternative locations in the uniqueness check. They
        # cannot establish position, but neither can they prove it impossible.
        if found is not None:
            return False
        found = position

    if found is None:
        return False
    first = found // FRAME_BYTES
    last = (found + len(key) + FRAME_BYTES - 1) // FRAME_BYTES
    return block.c2_masks is None or not any(block.c2_masks[first:last])


def _supported_shifts(
    block: ReadBlock,
    anchor: Anchor,
    nominal: int,
    low: int,
    high: int,
    cancel: CancellationToken,
) -> set[int]:
    """Require a majority of anchor frames in clean, whole matching fragments.

    A fragment that matches at another offset contradicts an otherwise plausible
    shift. A damaged fragment with no exact match does not locate the samples.
    C2 affects support, not this contradiction check. This avoids turning local
    dropped/duplicated samples into a guessed single shift.
    """
    frames = len(anchor.pcm) // FRAME_BYTES
    possible = set(range(low, high + 1))
    support: dict[int, int] = {}
    begin = 0

    while begin < frames:
        cancel.check()
        end = min(frames, begin + FRAGMENT_FRAMES)

        if frames - end < FRAGMENT_FRAMES:
            end = frames

        fragment = anchor.pcm[begin * FRAME_BYTES : end * FRAME_BYTES]
        first = (nominal + low + begin) * FRAME_BYTES
        stop = (nominal + high + end) * FRAME_BYTES
        matches: set[int] = set()
        offset = block.pcm.find(fragment, first, stop)

        while offset >= 0:
            cancel.check()

            if offset % FRAME_BYTES == 0:
                position = offset // FRAME_BYTES
                shift = position - nominal - begin
                matches.add(shift)

                if block.c2_masks is None or not any(
                    block.c2_masks[position : position + end - begin]
                ):
                    support[shift] = support.get(shift, 0) + end - begin

            offset = block.pcm.find(fragment, offset + 1, stop)

        if matches:
            possible.intersection_update(matches)

            if not possible:
                return set()

        begin = end

    return {shift for shift in possible if support.get(shift, 0) * 2 > frames}


def align_read(
    block: ReadBlock,
    wanted: SampleRange,
    anchor: Anchor | None,
    maximum_shift: int,
    cancel: CancellationToken,
) -> Candidate | None:
    cancel.check()
    origin = sector_position(block.start)
    first = wanted.start - origin
    count = wanted.frames

    if anchor is not None and (not anchor.pcm or len(anchor.pcm) % FRAME_BYTES):
        raise ValueError("Alignment requires complete nonempty anchor frames")

    nominal = anchor.start - origin if anchor is not None else 0

    def select(shift: int) -> Candidate | None:
        start, end = first + shift, first + shift + count
        if start < 0 or end * FRAME_BYTES > len(block.pcm):
            return None

        partial = False

        if anchor is not None:
            anchor_begin = nominal + shift
            anchor_end = anchor_begin + len(anchor.pcm) // FRAME_BYTES
            partial = block.pcm[
                anchor_begin * FRAME_BYTES : anchor_end * FRAME_BYTES
            ] != anchor.pcm or (
                block.c2_masks is not None
                and any(block.c2_masks[anchor_begin:anchor_end])
            )

        return Candidate(
            block.pcm[start * FRAME_BYTES : end * FRAME_BYTES],
            block.c2_masks[start:end] if block.c2_masks is not None else None,
            shift,
            partial,
        )

    if anchor is None:
        # No preceding accepted audio establishes a relative alignment yet.
        # Initial position comes from repeated agreement at the requested address.
        return select(0)

    # Both the anchor and the delivered audio must fit at every candidate shift.
    block_frames = len(block.pcm) // FRAME_BYTES
    low = max(-maximum_shift, -nominal, -first)
    high = min(
        maximum_shift,
        block_frames - nominal - len(anchor.pcm) // FRAME_BYTES,
        block_frames - first - count,
    )
    chosen: Candidate | None = None
    shifts = _supported_shifts(block, anchor, nominal, low, high, cancel)

    for shift in sorted(shifts, key=lambda value: (abs(value), value)):
        cancel.check()
        candidate = select(shift)
        if candidate is None:
            continue

        if chosen is not None and chosen.pcm != candidate.pcm:
            return None  # Repetition cannot choose between different outputs.

        if chosen is None:
            chosen = candidate
        else:
            # Equivalent audio retains every C2 warning and partial-overlap flag.
            merged = chosen.c2

            if (
                chosen.c2 is not None
                and candidate.c2 is not None
                and chosen.c2 != candidate.c2
            ):
                merged = bytes(
                    a | b for a, b in zip(chosen.c2, candidate.c2, strict=True)
                )

            chosen = Candidate(
                chosen.pcm,
                merged,
                chosen.shift,
                chosen.partial_overlap or candidate.partial_overlap,
            )

    return chosen
