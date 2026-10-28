"""Compiled repair arithmetic against independent scalar recurrences."""

import random

import ctdb_locator_reference
import pytest
from openaudiocopy_kernels import locator, shift_syndrome

from openaudiocopy.core.repair.ctdb.field import multiply, power


@pytest.mark.parametrize("count", range(17))
def test_locator_preserves_recurrence_for_arbitrary_syndromes(count: int) -> None:
    rng = random.Random(count)
    for _ in range(128):
        values = tuple(rng.randrange(65536) for _ in range(count))
        assert locator(values) == ctdb_locator_reference.locator(values)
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
    assert result == ctdb_locator_reference.locator(tuple(syndrome))
    assert len(result) == errors + 1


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
