"""Compiled repair arithmetic against the original Python implementation."""

import random

import pytest
from openaudiocopy_kernels import decode, locator, shift_syndrome
from support.oracles import ctdb_decoder
from support.oracles.ctdb_decoder import multiply, power


@pytest.mark.parametrize("count", range(17))
def test_locator_preserves_recurrence_for_arbitrary_syndromes(count: int) -> None:
    rng = random.Random(count)
    for _ in range(128):
        values = tuple(rng.randrange(65536) for _ in range(count))
        assert locator(values) == ctdb_decoder.locator(values)
    assert locator((0,) * count) == (1,)


@pytest.mark.parametrize("errors", range(1, 9))
def test_locator_for_known_error_positions(errors: int) -> None:
    syndrome = []
    for index in range(16):
        word = 0
        for position in range(errors):
            word ^= multiply(0x1234 + position, power((50 + position * 17) * index))
        syndrome.append(word)
    result = locator(tuple(syndrome))
    assert result == ctdb_decoder.locator(tuple(syndrome))
    assert len(result) == errors + 1


def outcome(
    syndrome: tuple[int, ...],
    blocks: int,
    *,
    search_offset: bool,
    erasures: tuple[int, ...],
    native: bool,
) -> tuple[tuple[int, int], ...] | str:
    """The corrections, or the refusal message, from one decoder."""
    decoder = decode if native else ctdb_decoder.decode
    try:
        return decoder(syndrome, blocks, search_offset=search_offset, erasures=erasures)
    except ValueError as error:
        return str(error)


@pytest.mark.parametrize("seed", range(24))
def test_decode_matches_the_python_decoder(seed: int) -> None:
    rng = random.Random(seed)
    for _ in range(200):
        count = rng.choice((4, 6, 8, 10, 16))
        blocks = rng.choice((1, 2, 31, 639, 4000, 65535))
        damaged = rng.sample(range(blocks), min(blocks, rng.randrange(0, 10)))
        syndrome = [0] * count
        for block in damaged:
            exponent = blocks - 1 - block
            magnitude = rng.randrange(1, 65536)
            for index in range(count):
                syndrome[index] ^= multiply(magnitude, power(exponent * index))
        if rng.random() < 0.2:
            syndrome = [rng.randrange(65536) for _ in range(count)]
        suspects = [
            block
            for block in damaged + rng.sample(range(blocks), min(blocks, 3))
            if rng.random() < 0.5
        ]
        erasures = tuple(dict.fromkeys(suspects))[:count]
        search_offset = rng.random() < 0.3
        arguments = (tuple(syndrome), blocks)
        options = {"search_offset": search_offset, "erasures": erasures}
        assert outcome(*arguments, **options, native=True) == outcome(
            *arguments, **options, native=False
        )


def test_decode_rejects_what_the_python_decoder_rejects() -> None:
    cases = [
        ((1, 2), 0, ()),
        ((1, 2), 65536, ()),
        ((1, 2), 8, (1, 1)),
        ((1, 2), 8, (8,)),
        ((1, 2), 8, (1, 2, 3)),
        ((0, 0, 0, 0), 8, (1,)),
    ]
    for syndrome, blocks, erasures in cases:
        assert outcome(
            syndrome, blocks, search_offset=False, erasures=erasures, native=True
        ) == outcome(
            syndrome, blocks, search_offset=False, erasures=erasures, native=False
        )


@pytest.mark.parametrize("forward", [False, True])
def test_shifted_syndromes_preserve_both_boundary_directions(forward: bool) -> None:
    rng = random.Random(721)
    for count in range(17):
        values = tuple(rng.randrange(65536) for _ in range(count))
        powers = tuple((power(i), power(-i), power(i * 639)) for i in range(count))
        for first, last in [(0, 0), (65535, 65535), (0x8000, 0xFFFF), (21873, 42031)]:
            expected = tuple(
                multiply(value ^ multiply(first, lead), direct) ^ last
                if forward
                else multiply(value ^ last, inverse) ^ multiply(first, lead)
                for value, (direct, inverse, lead) in zip(values, powers, strict=True)
            )
            assert shift_syndrome(values, first, last, powers, forward) == expected


def test_repair_kernels_reject_invalid_dimensions_and_words() -> None:
    with pytest.raises(ValueError):
        locator((0,) * 17)
    with pytest.raises(ValueError):
        shift_syndrome((1,), 0, 0, (), True)
    with pytest.raises(TypeError):
        locator((65536,))
    with pytest.raises(TypeError):
        shift_syndrome((), -1, 0, (), True)
