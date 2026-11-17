"""Rank original recovery templates and preserve already confirmed audio."""

from collections import Counter

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.units import SampleRange

from .agreement import ReadAgreement
from .fragments import SYNC_WORDS, WordRead
from .positions import MAX_PACKET_WORDS


def rank_alternate_templates(
    reads: tuple[WordRead, ...],
    end_word: int,
    total_reads: int,
    required: int,
    cancel: CancellationToken,
) -> tuple[WordRead, ...]:
    """Rank original packets by clean fragments shared by an acquisition majority.

    This score chooses where to retry mapping. It establishes no positions or
    audio values. Every fragment is examined, including an overlapping tail,
    so a damaged interval cannot fall between a sparse set of ranking probes.
    """
    cancel.check()
    if not reads or not SYNC_WORDS <= end_word <= MAX_PACKET_WORDS:
        return ()

    current = (reads[0].pcm[: end_word * 2], reads[0].flags[:end_word])
    candidates: dict[tuple[bytes, bytes], WordRead] = {}
    for read in sorted(reads, key=lambda item: (-item.words, item.acquisition_id)):
        cancel.check()
        if read.words < end_word:
            continue

        prefix = (read.pcm[: end_word * 2], read.flags[:end_word])
        if prefix != current:
            candidates.setdefault(prefix, read)

    if not candidates:
        return ()

    last = end_word - SYNC_WORDS
    positions = list(range(0, last + 1, SYNC_WORDS))
    if positions[-1] != last:
        positions.append(last)

    scores: Counter[tuple[bytes, bytes]] = Counter()
    for position in positions:
        cancel.check()
        end = position + SYNC_WORDS
        matches: Counter[bytes] = Counter()
        for read in reads:
            if read.words >= end and not any(read.flags[position:end]):
                matches[read.pcm[position * 2 : end * 2]] += 1

        for prefix in candidates:
            pcm, flags = prefix
            if any(flags[position:end]):
                continue
            count = matches[pcm[position * 2 : end * 2]]
            if count >= required and count * 2 > total_reads:
                scores[prefix] += 1

    if not scores:
        return ()

    return tuple(
        sorted(
            (read for prefix, read in candidates.items() if scores[prefix]),
            key=lambda read: (
                -scores[(read.pcm[: end_word * 2], read.flags[:end_word])],
                -read.words,
                read.acquisition_id,
            ),
        )
    )


def focus_template(
    candidates: tuple[WordRead, ...],
    reads: tuple[WordRead, ...],
    first_word: int,
    missing: tuple[SampleRange, ...],
    total_reads: int,
    required: int,
    cancel: CancellationToken,
) -> WordRead | None:
    """Choose a remaining original using values in the still unresolved ranges.

    Nominal values only rank the next mapping attempt. They cannot place samples
    or supply output; the chosen packet still undergoes every reconstruction check.
    """
    cancel.check()
    if not candidates or not missing:
        return None
    if len(candidates) == 1:
        return candidates[0]

    scores: Counter[int] = Counter()
    for region in missing:
        first = first_word + region.start * 2
        last = first_word + region.end * 2
        for position in range(first, last, 2):
            cancel.check()
            end = position + 2
            counts = Counter(
                read.pcm[position * 2 : end * 2]
                for read in reads
                if read.words >= end and not any(read.flags[position:end])
            )
            eligible = sum(counts.values()) + total_reads - len(reads)
            for candidate in candidates:
                if candidate.words < end or any(candidate.flags[position:end]):
                    continue
                count = counts[candidate.pcm[position * 2 : end * 2]]
                if count >= required and count * 2 > eligible:
                    scores[candidate.acquisition_id] += 1

    # Preserve the overall fragment ranking when candidates are equally useful
    # in the remaining holes. A shorter matching island must not displace a
    # better supported packet solely because its acquisition happened earlier.
    return min(
        enumerate(candidates),
        key=lambda item: (-scores[item[1].acquisition_id], item[0]),
    )[1]


def preserves_and_extends(
    baseline: ReadAgreement,
    alternative: ReadAgreement,
    cancel: CancellationToken,
) -> bool:
    """Accept a larger confirmed result only when it retains every earlier sample."""
    cancel.check()
    before = baseline.confirmed
    after = alternative.confirmed
    if sum(part.frames for part in after) <= sum(part.frames for part in before):
        return False

    index = 0
    for part in before:
        position = part.start
        end = part.start + part.frames
        while position < end:
            cancel.check()
            while (
                index < len(after)
                and after[index].start + after[index].frames <= position
            ):
                index += 1
            if index == len(after) or after[index].start > position:
                return False

            replacement = after[index]
            stop = min(end, replacement.start + replacement.frames)
            original_bytes = part.pcm[
                (position - part.start) * 4 : (stop - part.start) * 4
            ]
            replacement_bytes = replacement.pcm[
                (position - replacement.start) * 4 : (stop - replacement.start) * 4
            ]
            if original_bytes != replacement_bytes:
                return False
            position = stop

    return True
