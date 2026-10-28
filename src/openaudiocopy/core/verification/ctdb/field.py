"""GF(2^16) boundary arithmetic and portable block syndrome accumulation."""

POLYNOMIAL = 0x1100B


def multiply(left: int, right: int) -> int:
    result = 0
    while right:
        if right & 1:
            result ^= left
        right >>= 1
        left <<= 1
        if left & 0x10000:
            left ^= POLYNOMIAL
    return result


def power(exponent: int) -> int:
    result, base = 1, 2
    exponent %= 65535
    while exponent:
        if exponent & 1:
            result = multiply(result, base)
        base = multiply(base, base)
        exponent >>= 1
    return result


def parity_syndrome(words: tuple[int, ...]) -> tuple[int, ...]:
    """Legacy response parity coefficients evaluated at the field roots."""
    return tuple(_evaluate_parity(words, index) for index in range(len(words)))


def _evaluate_parity(words: tuple[int, ...], index: int) -> int:
    result = 0
    for position, word in enumerate(words):
        result ^= multiply(word, power(-(position + 1) * index))
    return result
