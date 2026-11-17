"""Independent checks of bulk coordinate translation and ownership predicates."""

import random
from array import array
from dataclasses import replace

import pytest

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.extraction.secure.fragments import (
    SYNC_WORDS,
    UNKNOWN,
    PairMapping,
    WordRead,
    map_from_fragment,
    map_read,
)
from openaudiocopy.core.extraction.secure.mapping import combine_mappings
from openaudiocopy.core.extraction.secure.ordering_evidence import (
    merge_ordering_conflicts,
)
from openaudiocopy.core.extraction.secure.positions import offset_positions


def _scalar_fragment(
    reference: WordRead,
    observed: WordRead,
    reference_start: int,
    observed_start: int,
) -> PairMapping:
    """Evaluate the unchanged mapping decisions with scalar coordinate arithmetic."""
    cancel = CancellationToken()
    suffix = map_read(
        replace(
            reference,
            pcm=reference.pcm[reference_start * 2 :],
            flags=reference.flags[reference_start:],
        ),
        replace(
            observed,
            pcm=observed.pcm[observed_start * 2 :],
            flags=observed.flags[observed_start:],
        ),
        cancel,
    )
    reference_end = reference_start + SYNC_WORDS
    observed_end = observed_start + SYNC_WORDS

    def reversed_prefix(read: WordRead, end: int) -> WordRead:
        words = [read.pcm[index : index + 2] for index in range(0, end * 2, 2)]
        return replace(
            read, pcm=b"".join(reversed(words)), flags=read.flags[:end][::-1]
        )

    prefix = map_read(
        reversed_prefix(reference, reference_end),
        reversed_prefix(observed, observed_end),
        cancel,
    )
    positions = array("i", [UNKNOWN]) * reference.words
    for index, value in enumerate(suffix.positions, reference_start):
        positions[index] = value + observed_start if value >= 0 else value
    for index in range(reference_start):
        value = prefix.positions[reference_end - index - 1]
        positions[index] = observed_end - value - 1 if value >= 0 else value
    insertions = {
        reference_start + boundary: (observed_start + start, count)
        for boundary, (start, count) in suffix.insertions.items()
    }
    for boundary, (start, count) in prefix.insertions.items():
        forward_boundary = reference_end - boundary
        if 0 < forward_boundary <= reference_start:
            insertions[forward_boundary] = observed_end - start - count, count
    return PairMapping(
        positions,
        insertions,
        prefix.discontinuities + suffix.discontinuities,
        prefix.ambiguous or suffix.ambiguous,
        merge_ordering_conflicts(
            tuple(
                (reference_start + first, reference_start + end)
                for first, end in suffix.ordering_conflicts
            ),
            tuple(
                (
                    max(0, reference_end - end),
                    min(reference_start, reference_end - first),
                )
                for first, end in prefix.ordering_conflicts
            ),
        ),
    )


@pytest.mark.parametrize("words", [0, 1, 31, 1023, 1024, 1025, 8193, 96000])
@pytest.mark.parametrize("offset", [0, 1, 587, 95999])
def test_bulk_translation_matches_scalar_markers_and_owns_its_array(
    words: int, offset: int
) -> None:
    rng = random.Random(words + offset)
    original = array("i", (rng.choice((-3, -2, -1, index)) for index in range(words)))
    saved = original.tobytes()
    result = offset_positions(original, offset, CancellationToken())
    assert result == array(
        "i", (value + offset if value >= 0 else value for value in original)
    )
    assert original.tobytes() == saved
    if result:
        result[0] = 199
        assert original.tobytes() == saved


@pytest.mark.parametrize("seed", range(12))
def test_fragment_translations_match_scalar_original_coordinates(seed: int) -> None:
    rng = random.Random(33871 + seed)
    words = 2100 + seed * 2
    pcm = rng.randbytes(words * 2)
    reference = WordRead(1, 30, 0, pcm, bytes(words))
    # Prefix and suffix damage exercise positive coordinates, absent/unknown
    # markers, repeated samples and insertion ownership on both sides of a seed.
    observed_words = [pcm[index : index + 2] for index in range(0, len(pcm), 2)]
    if seed % 3 == 0:
        del observed_words[80]
        observed_words[1800:1800] = observed_words[1799:1800]
        observed_start = 1023
    elif seed % 3 == 1:
        observed_words[80:80] = observed_words[79:80]
        del observed_words[1800]
        observed_start = 1025
    else:
        observed_words[80] = b"\x11\x22"
        observed_words[1800] = b"\x33\x44"
        observed_start = 1024
    flags = bytearray(words)
    if seed % 2:
        flags[79:83] = b"\x01" * 4
        flags[1799:1803] = b"\x01" * 4
    observed = WordRead(2, 30, 0, b"".join(observed_words), bytes(flags))
    before = (reference, observed)
    expected = _scalar_fragment(reference, observed, 1024, observed_start)
    actual = map_from_fragment(
        reference, observed, 1024, observed_start, CancellationToken()
    )
    assert actual == expected
    assert (reference, observed) == before


def test_duplicate_source_reuse_is_rejected_even_across_insertions() -> None:
    mapping = PairMapping(array("i", [0, 1, UNKNOWN, 3]), {2: (1, 1)}, 0)
    assert combine_mappings(None, mapping, CancellationToken(), source_words=4) is None
    assert mapping.positions == array("i", [0, 1, UNKNOWN, 3])


def test_translation_checks_cancellation_before_editing_a_chunk() -> None:
    token = CancellationToken()
    token.cancel()
    source = array("i", range(2049))
    with pytest.raises(JobCancelled):
        offset_positions(source, 10, token)
    assert source == array("i", range(2049))


@pytest.mark.parametrize(
    ("values", "offset"),
    [
        ([2**31 - 1], 1),
        ([0], -(2**31) - 1),
        ([0, 2**31 - 1], 1),
        ([0, 2**31 - 1], -(2**31)),
        ([2**31 - 1], -(2**32) + 1),
        ([-3, -2, -1], 2**80),
        ([], -(2**80)),
    ],
)
def test_translation_preserves_scalar_integer_bounds(
    values: list[int], offset: int
) -> None:
    source = array("i", values)
    before = source.tobytes()
    try:
        expected = array(
            "i", (value + offset if value >= 0 else value for value in source)
        )
    except OverflowError:
        with pytest.raises(OverflowError):
            offset_positions(source, offset, CancellationToken())
    else:
        assert offset_positions(source, offset, CancellationToken()) == expected
    assert source.tobytes() == before
