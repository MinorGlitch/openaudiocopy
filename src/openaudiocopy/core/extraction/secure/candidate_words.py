"""Assemble unverified words for an independent database check only."""

from array import array
from dataclasses import dataclass

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.units import SampleRange

from .fragments import WordRead
from .frame_sources import _complete_isolated_words
from .positions import MAX_PACKET_WORDS


@dataclass(frozen=True, slots=True)
class WordCandidates:
    pcm: bytes
    # One byte per output word. Zero means no candidate, not a zero sample.
    available: bytes


def word_candidates(
    word_count: int,
    origins: list[array[int]],
    reads: tuple[WordRead, ...],
    first: int,
    wanted: SampleRange,
    cancel: CancellationToken,
) -> WordCandidates:
    """Vote bits only at coordinates established by ordinary reconstruction.

    A result may never have occurred intact in a drive response. It supplies no
    secure-read agreement or source span, and every used word stays uncertain
    until an applicable independent reference verifies the candidate audio.
    """
    words = wanted.frames * 2
    if (
        not 0 <= word_count <= MAX_PACKET_WORDS
        or not 0 < words <= MAX_PACKET_WORDS
        or len(origins) != len(reads)
        or len({read.acquisition_id for read in reads}) != len(reads)
    ):
        raise ValueError("Invalid candidate word geometry or acquisition identities")
    origins = _complete_isolated_words(word_count, origins, cancel)
    output = bytearray(words * 2)
    available = bytearray(words)

    for word in range(words):
        if word % 128 == 0:
            cancel.check()
        coordinate = first + word
        if not 0 <= coordinate < word_count:
            continue
        values = []
        for read, origin in zip(reads, origins, strict=True):
            if coordinate >= len(origin):
                continue
            position = origin[coordinate]
            if not 0 <= position < read.words or read.flags[position]:
                continue
            values.append(
                int.from_bytes(read.pcm[position * 2 : position * 2 + 2], "little")
            )
        if not values:
            continue

        value = values[0]
        if any(other != value for other in values[1:]):
            value = 0
            for bit in range(16):
                ones = sum((other >> bit) & 1 for other in values)
                if ones * 2 == len(values):
                    break
                if ones * 2 > len(values):
                    value |= 1 << bit
            else:
                output[word * 2 : word * 2 + 2] = value.to_bytes(2, "little")
                available[word] = 1
            continue
        output[word * 2 : word * 2 + 2] = value.to_bytes(2, "little")
        available[word] = 1

    cancel.check()
    return WordCandidates(bytes(output), bytes(available))
