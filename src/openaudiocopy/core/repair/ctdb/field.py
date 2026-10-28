"""Small logarithm tables for repeated GF(2^16) repair calculations."""

from array import array
from functools import cache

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
