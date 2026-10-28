"""Select complete observed stereo frames; never synthesize bitwise repairs."""

import struct
from collections import Counter
from dataclasses import dataclass

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.units import SampleFramePosition, SampleRange

from .alignment import Candidate

VOTE_FRAMES = 256


@dataclass(frozen=True, slots=True)
class Consensus:
    pcm: bytes | None
    unresolved: tuple[SampleRange, ...]


def compare_reads(
    candidates: list[Candidate],
    frames: int,
    required: int,
    cancel: CancellationToken,
    *,
    unplaced_reads: int = 0,
) -> Consensus:
    """Require a strict majority and an explicit minimum independent count.

    The caller admits only distinct fresh acquisitions with established relative
    alignment. C2-marked frames contribute no vote. Ranges are relative to the
    requested block. The output contains complete observed stereo frames.
    """
    if frames <= 0 or required < 2 or unplaced_reads < 0:
        raise ValueError(
            "Consensus needs a nonempty block and at least two observations"
        )

    if any(
        len(c.pcm) != frames * 4 or (c.c2 is not None and len(c.c2) != frames)
        for c in candidates
    ):
        raise ValueError("Candidate geometry does not match the requested block")

    if len(candidates) < required:
        return Consensus(
            None, (SampleRange(SampleFramePosition(0), SampleFramePosition(frames)),)
        )

    cancel.check()

    if len(candidates) > unplaced_reads and all(
        c.pcm == candidates[0].pcm and not c.has_c2 for c in candidates
    ):
        return Consensus(candidates[0].pcm, ())

    output = bytearray()
    unresolved: list[SampleRange] = []
    for start in range(0, frames, VOTE_FRAMES):
        cancel.check()
        end = min(start + VOTE_FRAMES, frames)
        parts = [
            Candidate(
                pcm=c.pcm[start * 4 : end * 4],
                c2=c.c2[start:end] if c.c2 is not None else None,
            )
            for c in candidates
        ]
        # Local damage must not force frame-by-frame voting over clean spans.
        # Keep every observation and the same unknown-evidence denominator.
        if len(parts) > unplaced_reads and all(
            c.pcm == parts[0].pcm and not c.has_c2 for c in parts
        ):
            result = Consensus(parts[0].pcm, ())
        else:
            result = _vote_frames(parts, end - start, required, unplaced_reads)

        if result.pcm is not None:
            output.extend(result.pcm)
        for span in result.unresolved:
            first, last = start + span.start, start + span.end
            if unresolved and unresolved[-1].end == first:
                first = unresolved.pop().start
            unresolved.append(
                SampleRange(SampleFramePosition(first), SampleFramePosition(last))
            )

    cancel.check()
    return Consensus(None if unresolved else bytes(output), tuple(unresolved))


def _vote_frames(
    candidates: list[Candidate], frames: int, required: int, unplaced_reads: int
) -> Consensus:
    """Scalar fallback over a bounded chunk; the caller checks cancellation."""
    output = bytearray(frames * 4)
    unresolved: list[SampleRange] = []
    missing_start: int | None = None
    words = [struct.iter_unpack("<I", candidate.pcm) for candidate in candidates]

    for position, values in enumerate(zip(*words, strict=True)):
        counts = Counter(
            value[0]
            for value, candidate in zip(values, candidates, strict=True)
            if candidate.c2 is None or not candidate.c2[position]
        )
        winner, count = counts.most_common(1)[0] if counts else (0, 0)
        accepted = count >= required and count * 2 > counts.total() + unplaced_reads

        if accepted:
            struct.pack_into("<I", output, position * 4, winner)

            if missing_start is not None:
                unresolved.append(
                    SampleRange(
                        SampleFramePosition(missing_start),
                        SampleFramePosition(position),
                    )
                )
                missing_start = None
        elif missing_start is None:
            missing_start = position

    if missing_start is not None:
        unresolved.append(
            SampleRange(SampleFramePosition(missing_start), SampleFramePosition(frames))
        )

    return Consensus(None if unresolved else bytes(output), tuple(unresolved))
