"""Check each output stereo frame exists intact in independent acquisitions."""

from array import array
from collections import Counter

import numpy as np

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import ReadBlock
from openaudiocopy.core.models.recovery import FragmentSource, ReconstructedSpan
from openaudiocopy.core.models.units import (
    FRAMES_PER_SECTOR,
    SampleFramePosition,
    SampleRange,
)

from .agreement import ReadAgreement
from .confidence import ordering_mask, required_support
from .fragments import DELETED, SYNC_WORDS, UNAVAILABLE, UNKNOWN, WordRead
from .positions import word_positions

MAX_SOURCE_SPANS = 4096


def needs_following_context(
    agreement: ReadAgreement,
    origins: list[array[int]],
    reads: tuple[WordRead, ...],
    first_word: int,
    wanted: SampleRange,
    blocks: list[ReadBlock],
    required: int,
    cancel: CancellationToken,
) -> bool:
    """Identify missing tail placement that another command can surround.

    Nominal whole-frame agreement only selects an acquisition strategy here.
    It cannot place samples, supply accepted PCM or reduce the original vote.
    """
    if agreement.pcm is not None or not agreement.confirmed:
        return False

    first_tail = max(0, wanted.frames - (SYNC_WORDS + 1) // 2)
    for missing in agreement.unresolved:
        for frame in range(max(first_tail, missing.start), missing.end):
            cancel.check()
            index = first_word + frame * 2
            absolute_word = (wanted.start + frame) * 2
            unplaced_tail = False
            for read, origin in zip(reads, origins, strict=True):
                end_word = (
                    read.read_start * FRAMES_PER_SECTOR * 2
                    + read.word_offset
                    + read.words
                )
                if not absolute_word < end_word <= wanted.end * 2:
                    continue
                if (
                    index < 0
                    or index + 1 >= len(origin)
                    or UNKNOWN in origin[index : index + 2]
                ):
                    unplaced_tail = True
                    break
            if not unplaced_tail:
                continue

            counts: Counter[bytes] = Counter()
            for block in blocks:
                relative = wanted.start + frame - block.start * FRAMES_PER_SECTOR
                if not 0 <= relative < len(block.pcm) // 4:
                    continue
                if block.c2_masks is not None and block.c2_masks[relative]:
                    continue
                counts[block.pcm[relative * 4 : (relative + 1) * 4]] += 1
            support = max(counts.values(), default=0)
            if support >= required and support * 2 > len(blocks):
                return True
    return False


class _SourceRuns:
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
            if len(self.spans) >= MAX_SOURCE_SPANS:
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
        if index < 0 or index + words > len(origin):
            return None
        left = origin[index]
        if (
            left < 0
            or left + words > read.words
            or origin[index : index + words] != word_positions(left, left + words)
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


def _complete_isolated_words(
    word_count: int,
    origins: list[array[int]],
    cancel: CancellationToken,
) -> list[array[int]]:
    """Locate a single word between two already ordered original positions.

    The output slots have passed ordering. Original positions p and p+2 leave
    exactly one word between them. Read frozen rows so additions cannot extend
    another gap, and keep these coordinates out of mapping and anchor searches.
    """
    result = origins
    for index, origin in enumerate(origins):
        cancel.check()
        values = np.frombuffer(origin, dtype=np.intc)
        replacement = None
        limit = min(word_count, len(origin)) - 1

        for first in range(1, limit, 8192):
            cancel.check()
            last = min(limit, first + 8192)
            before = values[first - 1 : last - 1]
            after = values[first + 1 : last + 1]
            missing = (
                (values[first:last] == UNKNOWN)
                & (before >= 0)
                & (after >= 0)
                & (after == before + 2)
            )
            if not np.any(missing):
                continue

            if replacement is None:
                if result is origins:
                    result = list(origins)
                result[index] = array("i", origin)
                replacement = np.frombuffer(result[index], dtype=np.intc)

            positions = np.flatnonzero(missing)
            replacement[first + positions] = before[positions] + 1

    return result


def _possible_clean_frame(read: WordRead, left: int, right: int) -> bool:
    """Rule out impossible intact frames without assigning unknown coordinates."""
    if left in (DELETED, UNAVAILABLE) or right in (DELETED, UNAVAILABLE):
        return False
    if left == right == UNKNOWN:
        return True

    if left >= 0:
        if read.flags[left]:
            return False
        if right == UNKNOWN:
            return left + 1 < read.words and not read.flags[left + 1]
    if right >= 0:
        if read.flags[right]:
            return False
        if left == UNKNOWN:
            return right > 0 and not read.flags[right - 1]
    return left >= 0 and right == left + 1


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
    ordering_conflicts: tuple[SampleRange, ...] = (),
) -> tuple[ReadAgreement, tuple[ReconstructedSpan, ...]]:
    origins = _complete_isolated_words(word_count, origins, cancel)
    runs = _SourceRuns(reads)
    missing: list[SampleRange] = []
    output = bytearray(wanted.frames * 4)
    conflicting_ranges: list[SampleRange] = []
    order_mask = ordering_mask(wanted.frames, ordering_conflicts)

    frame = 0
    while frame < wanted.frames:
        if frame % 128 == 0:
            cancel.check()

        index = first + frame * 2
        span = None
        length = min(128, wanted.frames - frame)
        if (
            frame % 128 == 0
            and index >= 0
            and index + length * 2 <= word_count
            and len(reads)
            >= required_support(len(reads), len(reads) + unplaced_reads, required)
            and not any(order_mask[frame : frame + length])
        ):
            span = _unanimous_span(reads, origins, index, length)
        if span is not None:
            pcm, positions = span
            absolute = SampleFramePosition(wanted.start + frame)
            if not runs.append(absolute, positions, length):
                missing.append(
                    SampleRange(
                        SampleFramePosition(frame),
                        SampleFramePosition(wanted.frames),
                    )
                )
                break
            output[frame * 4 : (frame + length) * 4] = pcm
            frame += length
            continue

        observations: list[tuple[bytes, int, int]] = []
        eligible = unplaced_reads

        if index >= 0 and index + 2 <= word_count:
            for read_index, (read, origin) in enumerate(
                zip(reads, origins, strict=True)
            ):
                left, right = origin[index], origin[index + 1]

                # An intact frame requires adjacent original words. A known
                # word can rule out its only partner through C2 or a packet
                # boundary, but it never supplies that partner's coordinate.
                if not _possible_clean_frame(read, left, right):
                    continue
                eligible += 1
                if left >= 0 and right == left + 1:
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

        needed = required_support(
            count, eligible, required, ordering_conflict=bool(order_mask[frame])
        )
        if count < needed:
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
        if len(counts) > 1:
            conflict_start = SampleFramePosition(frame)
            if conflicting_ranges and conflicting_ranges[-1].end == conflict_start:
                conflict_start = conflicting_ranges.pop().start
            conflicting_ranges.append(
                SampleRange(conflict_start, SampleFramePosition(frame + 1))
            )
        output[frame * 4 : (frame + 1) * 4] = value
        positions = tuple(
            (read_index, word)
            for observed, read_index, word in observations
            if observed == value
        )

        if not runs.append(absolute, positions):
            missing.append(
                SampleRange(
                    SampleFramePosition(frame), SampleFramePosition(wanted.frames)
                )
            )
            break

        frame += 1

    if missing:
        return ReadAgreement.from_selection(
            bytes(output),
            tuple(missing),
            conflicting_ranges=tuple(conflicting_ranges),
            ordering_conflicts=ordering_conflicts,
        ), runs.finish()

    return ReadAgreement(
        bytes(output),
        (),
        conflicting_ranges=tuple(conflicting_ranges),
        ordering_conflicts=ordering_conflicts,
    ), runs.finish()
