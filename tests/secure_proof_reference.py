"""Pre-optimization frame proof used only for differential recovery tests."""

from array import array
from collections import Counter

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.extraction.secure.consensus import Consensus
from openaudiocopy.core.extraction.secure.fragments import UNKNOWN, WordRead
from openaudiocopy.core.models.recovery import FragmentSource, ReconstructedSpan
from openaudiocopy.core.models.units import SampleFramePosition, SampleRange

MAX_PROVENANCE_SPANS = 4096


def prove_frames(
    word_count: int,
    origins: list[array[int]],
    reads: tuple[WordRead, ...],
    first: int,
    wanted: SampleRange,
    required: int,
    cancel: CancellationToken,
    *,
    unplaced_reads: int = 0,
) -> tuple[Consensus, tuple[ReconstructedSpan, ...]]:
    spans: list[ReconstructedSpan] = []
    missing: list[SampleRange] = []
    output = bytearray(wanted.frames * 4)

    for frame in range(wanted.frames):
        if frame % 128 == 0:
            cancel.check()

        index = first + frame * 2
        observations: list[tuple[bytes, FragmentSource]] = []
        eligible = unplaced_reads

        if index + 2 <= word_count:
            for read, origin in zip(reads, origins, strict=True):
                left, right = origin[index : index + 2]

                if left == UNKNOWN or right == UNKNOWN:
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

        if count < required or count * 2 <= eligible:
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
        elif len(spans) < MAX_PROVENANCE_SPANS:
            spans.append(
                ReconstructedSpan(
                    SampleRange(absolute, SampleFramePosition(absolute + 1)), sources
                )
            )
        else:
            return Consensus(
                None,
                (
                    *missing,
                    SampleRange(
                        SampleFramePosition(frame), SampleFramePosition(wanted.frames)
                    ),
                ),
            ), ()

    if missing:
        return Consensus(None, tuple(missing)), ()

    return Consensus(bytes(output), ()), tuple(spans)
