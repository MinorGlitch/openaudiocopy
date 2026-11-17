"""Pre-optimization frame selection used only for differential recovery tests."""

from array import array
from collections import Counter

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.extraction.secure.agreement import ReadAgreement
from openaudiocopy.core.extraction.secure.fragments import UNKNOWN, WordRead
from openaudiocopy.core.models.recovery import FragmentSource, ReconstructedSpan
from openaudiocopy.core.models.units import SampleFramePosition, SampleRange

MAX_SOURCE_SPANS = 4096


def select_frames(
    word_count: int,
    origins: list[array[int]],
    reads: tuple[WordRead, ...],
    first: int,
    wanted: SampleRange,
    required: int,
    cancel: CancellationToken,
    *,
    unplaced_reads: int = 0,
) -> tuple[ReadAgreement, tuple[ReconstructedSpan, ...]]:
    spans: list[ReconstructedSpan] = []
    missing: list[SampleRange] = []
    output = bytearray(wanted.frames * 4)

    # Enumerate possible clean pairs once, independently of the optimized
    # voter's fixed-partner checks. Index both partially known patterns.
    partial_pairs: list[set[tuple[int, int]]] = []
    for read in reads:
        cancel.check()
        possibilities = set()
        for position in range(read.words - 1):
            if position % 1024 == 0:
                cancel.check()
            if not any(read.flags[position : position + 2]):
                possibilities.add((position, UNKNOWN))
                possibilities.add((UNKNOWN, position + 1))
        partial_pairs.append(possibilities)

    for frame in range(wanted.frames):
        if frame % 128 == 0:
            cancel.check()

        index = first + frame * 2
        observations: list[tuple[bytes, FragmentSource]] = []
        eligible = unplaced_reads

        if index + 2 <= word_count:
            for read, origin, possibilities in zip(
                reads, origins, partial_pairs, strict=True
            ):
                left, right = origin[index : index + 2]

                if left == right == UNKNOWN or (left, right) in possibilities:
                    eligible += 1

                if (
                    left >= 0
                    and right == left + 1
                    and not any(read.flags[left : right + 1])
                ):
                    eligible += 1
                    observations.append(
                        (
                            read.pcm[left * 2 : (right + 1) * 2],
                            FragmentSource(
                                read.acquisition_id,
                                read.read_start,
                                read.word_offset + left,
                            ),
                        )
                    )

        counts = Counter(value for value, _ in observations)
        value, count = counts.most_common(1)[0] if counts else (b"", 0)
        absolute = SampleFramePosition(wanted.start + frame)

        minimum = min(3, required) if count == eligible else required
        if count < minimum or count * 2 <= eligible:
            relative = SampleFramePosition(frame)

            if missing and missing[-1].end == relative:
                missing[-1] = SampleRange(
                    missing[-1].start, SampleFramePosition(frame + 1)
                )
            else:
                missing.append(SampleRange(relative, SampleFramePosition(frame + 1)))

            continue

        # Word ordering establishes coordinates, not values. Choose the complete
        # original stereo frame here, even if the template word was C2-marked.
        output[frame * 4 : (frame + 1) * 4] = value
        sources = tuple(
            source for observed, source in observations if observed == value
        )

        if (
            spans
            and spans[-1].source.end == absolute
            and sources
            == tuple(
                FragmentSource(
                    source.acquisition_id,
                    source.read_start,
                    source.word_offset + spans[-1].source.frames * 2,
                )
                for source in spans[-1].observations
            )
        ):
            spans[-1] = ReconstructedSpan(
                SampleRange(spans[-1].source.start, SampleFramePosition(absolute + 1)),
                spans[-1].observations,
            )
        elif len(spans) < MAX_SOURCE_SPANS:
            spans.append(
                ReconstructedSpan(
                    SampleRange(absolute, SampleFramePosition(absolute + 1)), sources
                )
            )
        else:
            return ReadAgreement(
                None,
                (
                    *missing,
                    SampleRange(
                        SampleFramePosition(frame), SampleFramePosition(wanted.frames)
                    ),
                ),
            ), tuple(spans)

    if missing:
        return ReadAgreement(None, tuple(missing)), tuple(spans)

    return ReadAgreement(bytes(output), ()), tuple(spans)
