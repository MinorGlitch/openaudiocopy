"""Decode word errors from a difference of two Reed–Solomon syndromes."""

from openaudiocopy_kernels import locator as locator

from .field import ORDER, divide, multiply, power, tables
from .polynomial import roots


def _magnitudes(
    exponents: tuple[int, ...], syndrome: tuple[int, ...]
) -> tuple[int, ...]:
    size = len(exponents)
    rows = [
        [power(exponent * index) for exponent in exponents] + [syndrome[index]]
        for index in range(size)
    ]
    for column in range(size):
        pivot = next((i for i in range(column, size) if rows[i][column]), None)
        if pivot is None:
            raise ValueError("Singular recovery equations")
        rows[column], rows[pivot] = rows[pivot], rows[column]
        scale = rows[column][column]
        rows[column] = [divide(value, scale) for value in rows[column]]
        for index in range(size):
            if index == column:
                continue
            scale = rows[index][column]
            rows[index] = [
                left ^ multiply(scale, right)
                for left, right in zip(rows[index], rows[column], strict=True)
            ]
    return tuple(row[-1] for row in rows)


def decode(
    syndrome: tuple[int, ...], blocks: int, *, search_offset: bool = False
) -> tuple[tuple[int, int], ...]:
    if not any(syndrome):
        return ()
    polynomial = locator(syndrome)
    degree = len(polynomial) - 1
    maximum = len(syndrome) // 2
    # At unknown offsets, arbitrary differences commonly fit a full-capacity
    # recurrence. Require spare evidence, as the reference offset finder does.
    if degree == 0 or degree > maximum or (search_offset and degree == maximum):
        raise ValueError("Damage exceeds the available recovery evidence")

    logarithms = tables()[1]
    exponents = tuple((-logarithms[root]) % ORDER for root in roots(polynomial))
    if any(exponent >= blocks for exponent in exponents):
        raise ValueError("Recovery points outside the checksum window")
    magnitudes = _magnitudes(exponents, syndrome)
    if not all(magnitudes):
        raise ValueError("Recovery contains an empty correction")
    for index, expected in enumerate(syndrome):
        actual = 0
        for exponent, magnitude in zip(exponents, magnitudes, strict=True):
            actual ^= multiply(magnitude, power(exponent * index))
        if actual != expected:
            raise ValueError("Recovery does not satisfy every syndrome")
    return tuple(
        sorted(
            (blocks - 1 - exponent, magnitude)
            for exponent, magnitude in zip(exponents, magnitudes, strict=True)
        )
    )
