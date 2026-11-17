"""Scalar voter retained as an independent optimization reference."""

import struct
from collections import Counter

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.extraction.secure.agreement import ReadAgreement
from openaudiocopy.core.extraction.secure.alignment import Candidate
from openaudiocopy.core.models.units import SampleFramePosition, SampleRange


def compare_reads(
    candidates: list[Candidate],
    frames: int,
    required: int,
    cancel: CancellationToken,
    *,
    unplaced_reads: int = 0,
    ordering_conflicts: tuple[SampleRange, ...] = (),
) -> ReadAgreement:
    """Require a strict majority and an explicit minimum independent count.

    The caller admits only distinct fresh acquisitions with established relative
    alignment. C2-marked frames contribute no vote. Ranges are relative to the
    requested block. The output contains complete observed stereo frames.
    """
    if frames <= 0 or required < 2 or unplaced_reads < 0:
        raise ValueError(
            "ReadAgreement needs a nonempty block and at least two observations"
        )

    if any(
        len(c.pcm) != frames * 4 or (c.c2 is not None and len(c.c2) != frames)
        for c in candidates
    ):
        raise ValueError("Candidate geometry does not match the requested block")

    if not candidates:
        return ReadAgreement(
            None, (SampleRange(SampleFramePosition(0), SampleFramePosition(frames)),)
        )

    cancel.check()

    output = bytearray(frames * 4)
    unresolved: list[SampleRange] = []
    missing_start: int | None = None
    words = [struct.iter_unpack("<I", candidate.pcm) for candidate in candidates]

    for position, values in enumerate(zip(*words, strict=True)):
        if position % 1024 == 0:
            cancel.check()

        counts = Counter(
            value[0]
            for value, candidate in zip(values, candidates, strict=True)
            if candidate.c2 is None or not candidate.c2[position]
        )
        winner, count = counts.most_common(1)[0] if counts else (0, 0)
        eligible = counts.total() + unplaced_reads
        disputed_order = any(
            span.start <= position < span.end for span in ordering_conflicts
        )
        unanimous = count == eligible and not disputed_order
        minimum = min(3, required) if unanimous else required
        accepted = count >= minimum and count * 2 > eligible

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

    cancel.check()
    return ReadAgreement(
        None if unresolved else bytes(output),
        tuple(unresolved),
        ordering_conflicts=ordering_conflicts,
    )
