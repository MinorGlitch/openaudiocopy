"""Prove each output stereo frame exists intact in independent acquisitions."""

from array import array
from collections import Counter

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.recovery import FragmentSource, ReconstructedSpan
from openaudiocopy.core.models.units import SampleFramePosition, SampleRange

from .consensus import Consensus
from .fragments import UNKNOWN, WordRead

MAX_PROVENANCE_SPANS = 4096


class _ProofRuns:
    """Build source records once per continuous run, rather than once per frame."""

    def __init__(self, reads: tuple[WordRead, ...]) -> None:
        self.reads = reads
        self.spans: list[ReconstructedSpan] = []
        self.positions: tuple[tuple[int, int], ...] = ()
        self.start = SampleFramePosition(0)
        self.end = SampleFramePosition(0)

    def _flush(self) -> None:
        if not self.positions:
            return
        self.spans.append(
            ReconstructedSpan(
                SampleRange(self.start, self.end),
                tuple(
                    FragmentSource(
                        self.reads[index].acquisition_id,
                        self.reads[index].read_start,
                        self.reads[index].word_offset + word,
                    )
                    for index, word in self.positions
                ),
            )
        )
        self.positions = ()

    def append(
        self,
        absolute: SampleFramePosition,
        positions: tuple[tuple[int, int], ...],
        frames: int = 1,
    ) -> bool:
        delta = (absolute - self.start) * 2
        continuing = (
            bool(self.positions)
            and absolute == self.end
            and len(positions) == len(self.positions)
            and all(
                index == previous_index and word == previous_word + delta
                for (index, word), (previous_index, previous_word) in zip(
                    positions, self.positions, strict=True
                )
            )
        )
        if not continuing:
            self._flush()
            if len(self.spans) >= MAX_PROVENANCE_SPANS:
                return False
            self.start = absolute
            self.positions = positions
        self.end = SampleFramePosition(absolute + frames)
        return True

    def finish(self) -> tuple[ReconstructedSpan, ...]:
        self._flush()
        return tuple(self.spans)


def _unanimous_span(
    reads: tuple[WordRead, ...],
    origins: list[array[int]],
    index: int,
    frames: int,
) -> tuple[bytes, tuple[tuple[int, int], ...]] | None:
    """Recognize exactly the same intact, clean observations for a whole span."""
    pcm: bytes | None = None
    positions = []
    words = frames * 2
    for read_index, (read, origin) in enumerate(zip(reads, origins, strict=True)):
        left = origin[index]
        if left < 0 or origin[index : index + words] != array(
            "i", range(left, left + words)
        ):
            return None
        if read.flags.count(0, left, left + words) != words:
            return None
        observed = read.pcm[left * 2 : (left + words) * 2]
        if pcm is None:
            pcm = observed
        elif observed != pcm:
            return None
        positions.append((read_index, left))
    return (pcm, tuple(positions)) if pcm is not None else None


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
    runs = _ProofRuns(reads)
    missing: list[SampleRange] = []
    output = bytearray(wanted.frames * 4)

    frame = 0
    while frame < wanted.frames:
        if frame % 128 == 0:
            cancel.check()

        index = first + frame * 2
        span = None
        length = min(128, wanted.frames - frame)
        if (
            frame % 128 == 0
            and index + length * 2 <= word_count
            and len(reads) >= required
            and len(reads) > unplaced_reads
        ):
            span = _unanimous_span(reads, origins, index, length)
        if span is not None:
            pcm, positions = span
            absolute = SampleFramePosition(wanted.start + frame)
            if not runs.append(absolute, positions, length):
                return Consensus(
                    None,
                    (
                        *missing,
                        SampleRange(
                            SampleFramePosition(frame),
                            SampleFramePosition(wanted.frames),
                        ),
                    ),
                ), ()
            output[frame * 4 : (frame + length) * 4] = pcm
            frame += length
            continue

        observations: list[tuple[bytes, int, int]] = []
        eligible = unplaced_reads

        if index + 2 <= word_count:
            for read_index, (read, origin) in enumerate(
                zip(reads, origins, strict=True)
            ):
                left, right = origin[index], origin[index + 1]

                if left == UNKNOWN or right == UNKNOWN:
                    eligible += 1

                if (
                    left >= 0
                    and right == left + 1
                    and not read.flags[left]
                    and not read.flags[right]
                ):
                    eligible += 1
                    observations.append(
                        (
                            read.pcm[left * 2 : (right + 1) * 2],
                            read_index,
                            left,
                        )
                    )

        counts = Counter(value for value, _, _ in observations)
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

            frame += 1
            continue

        # Word ordering establishes coordinates, not values. Choose the complete
        # original stereo frame here, even if the template word was C2-marked.
        output[frame * 4 : (frame + 1) * 4] = value
        positions = tuple(
            (read_index, word)
            for observed, read_index, word in observations
            if observed == value
        )

        if not runs.append(absolute, positions):
            return Consensus(
                None,
                (
                    *missing,
                    SampleRange(
                        SampleFramePosition(frame), SampleFramePosition(wanted.frames)
                    ),
                ),
            ), ()

        frame += 1

    if missing:
        return Consensus(None, tuple(missing)), ()

    return Consensus(bytes(output), ()), runs.finish()
