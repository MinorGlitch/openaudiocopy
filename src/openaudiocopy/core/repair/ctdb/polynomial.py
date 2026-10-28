"""Low-degree polynomials, coefficients ordered from constant to highest power."""

from functools import lru_cache

from .field import divide, multiply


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
