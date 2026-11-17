"""Decode word errors and known suspect positions from CTDB syndrome differences."""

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
    syndrome: tuple[int, ...],
    blocks: int,
    *,
    search_offset: bool = False,
    erasures: tuple[int, ...] = (),
) -> tuple[tuple[int, int], ...]:
    if type(blocks) is not int or not 1 <= blocks <= ORDER:
        raise ValueError("Invalid recovery block count")
    if (
        len(erasures) > len(syndrome)
        or len(set(erasures)) != len(erasures)
        or any(type(block) is not int or not 0 <= block < blocks for block in erasures)
    ):
        raise ValueError("Invalid recovery erasure positions")
    if not any(syndrome):
        return ()

    known = tuple(blocks - 1 - block for block in erasures)
    reduced = syndrome
    for exponent in known:
        factor = power(exponent)
        # S[j+1] + X*S[j] cancels the contribution at known location X.
        # Each erasure consumes one equation; unknown locations consume two.
        reduced = tuple(
            right ^ multiply(factor, left)
            for left, right in zip(reduced[:-1], reduced[1:], strict=True)
        )
    polynomial = locator(reduced) if any(reduced) else (1,)
    degree = len(polynomial) - 1
    used = 2 * degree + len(known)
    # At unknown offsets, arbitrary differences commonly fit a full-capacity
    # recurrence. Require spare parity symbols, as the reference offset finder does.
    if (
        degree + len(known) == 0
        or used > len(syndrome)
        or (search_offset and used >= len(syndrome))
    ):
        raise ValueError("Damage exceeds the available parity data")

    logarithms = tables()[1]
    unknown = (
        tuple((-logarithms[root]) % ORDER for root in roots(polynomial))
        if degree
        else ()
    )
    exponents = (*known, *unknown)
    if len(set(exponents)) != len(exponents):
        raise ValueError("Recovery repeats an erasure location")
    if any(exponent >= blocks for exponent in exponents):
        raise ValueError("Recovery points outside the checksum window")
    magnitudes = _magnitudes(exponents, syndrome)
    # A disputed location may already contain the correct value. Its zero
    # magnitude is legitimate; unknown-error roots must describe actual changes.
    if not all(magnitudes[len(known) :]):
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
            if magnitude
        )
    )
