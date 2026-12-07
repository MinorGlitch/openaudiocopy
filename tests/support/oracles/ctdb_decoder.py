"""The original Python CTDB decoder, kept as a differential oracle for the native one.

It decodes word errors and known suspect positions from CTDB syndrome
differences with GF(2^16) logarithm tables and low-degree polynomials, whose
coefficients run from the constant term to the highest power.
"""

from array import array
from functools import cache, lru_cache

from openaudiocopy.core.verification.ctdb.field import POLYNOMIAL

ORDER = 65535


@cache
def tables() -> tuple[array[int], array[int]]:
    exponents = array("H", [0]) * (2 * ORDER)
    logarithms = array("H", [0]) * (ORDER + 1)
    value = 1
    for index in range(ORDER):
        exponents[index] = exponents[index + ORDER] = value
        logarithms[value] = index
        value <<= 1
        if value & 0x10000:
            value ^= POLYNOMIAL
    return exponents, logarithms


def multiply(left: int, right: int) -> int:
    if not left or not right:
        return 0
    exp, log = tables()
    return exp[log[left] + log[right]]


def divide(left: int, right: int) -> int:
    if not right:
        raise ValueError("Zero divisor in recovery equations")
    if not left:
        return 0
    exp, log = tables()
    return exp[(log[left] - log[right]) % ORDER]


def power(exponent: int) -> int:
    return tables()[0][exponent % ORDER]


def trim(values: list[int]) -> list[int]:
    while len(values) > 1 and values[-1] == 0:
        values.pop()
    return values


def remainder(values: list[int], divisor: list[int]) -> list[int]:
    result = values.copy()
    while len(result) >= len(divisor) and result != [0]:
        scale = divide(result[-1], divisor[-1])
        offset = len(result) - len(divisor)
        for index, value in enumerate(divisor):
            result[offset + index] ^= multiply(scale, value)
        trim(result)
    return result


def monic(values: list[int]) -> list[int]:
    return [divide(value, values[-1]) for value in values]


def gcd(left: list[int], right: list[int]) -> list[int]:
    while right != [0]:
        left, right = right, remainder(left, right)
    return monic(left)


def quotient(values: list[int], divisor: list[int]) -> list[int]:
    result = [0] * (len(values) - len(divisor) + 1)
    remaining = values.copy()
    while len(remaining) >= len(divisor) and remaining != [0]:
        offset = len(remaining) - len(divisor)
        scale = divide(remaining[-1], divisor[-1])
        result[offset] = scale
        for index, value in enumerate(divisor):
            remaining[offset + index] ^= multiply(scale, value)
        trim(remaining)
    if remaining != [0]:
        raise ValueError("Recovery locator did not factor exactly")
    return trim(result)


@lru_cache(maxsize=512)
def roots(coefficients: tuple[int, ...]) -> tuple[int, ...]:
    """Factor with field traces instead of scanning every possible sample position.

    The trace pairing separates any two field elements in at most 16 basis steps.
    Repeated error positions across adjacent lanes share the bounded result cache.
    """
    polynomial = monic(list(coefficients))
    factors = [polynomial]
    for bit in range(16):
        if all(len(factor) == 2 for factor in factors):
            break
        term = remainder([0, 1 << bit], polynomial)
        trace = [0] * (len(polynomial) - 1)
        for _ in range(16):
            for index, value in enumerate(term):
                trace[index] ^= value
            squared = [0] * (2 * len(term) - 1)
            for index, value in enumerate(term):
                squared[2 * index] = multiply(value, value)
            term = remainder(trim(squared), polynomial)

        split = []
        for factor in factors:
            if len(factor) == 2:
                split.append(factor)
                continue
            divisor = gcd(factor, trim(trace.copy()))
            if 1 < len(divisor) < len(factor):
                split.extend((divisor, quotient(factor, divisor)))
            else:
                split.append(factor)
        factors = split

    if len(factors) != len(polynomial) - 1 or any(len(f) != 2 for f in factors):
        raise ValueError("Recovery locator has no distinct field roots")
    result = tuple(sorted(divide(factor[0], factor[1]) for factor in factors))
    if not all(result) or len(set(result)) != len(result):
        raise ValueError("Recovery locator has invalid roots")
    return result


def locator(syndrome: tuple[int, ...]) -> tuple[int, ...]:
    """Berlekamp–Massey recurrence for syndromes starting at alpha**0."""
    current, previous = [1], [1]
    degree, distance, last = 0, 1, 1
    for step, value in enumerate(syndrome):
        discrepancy = value
        for index in range(1, degree + 1):
            discrepancy ^= multiply(current[index], syndrome[step - index])
        if discrepancy == 0:
            distance += 1
            continue

        saved = current.copy()
        scale = divide(discrepancy, last)
        current.extend([0] * max(0, len(previous) + distance - len(current)))
        for index, coefficient in enumerate(previous):
            current[index + distance] ^= multiply(scale, coefficient)
        if 2 * degree <= step:
            degree = step + 1 - degree
            previous, last, distance = saved, discrepancy, 1
        else:
            distance += 1
    return tuple(trim(current))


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
