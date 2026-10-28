"""Linear CRC-32 concatenation operator for a fixed byte length."""

from functools import cache


def apply(matrix: tuple[int, ...], value: int) -> int:
    result = 0
    while value:
        bit = value & -value
        result ^= matrix[bit.bit_length() - 1]
        value ^= bit
    return result


def shift_matrix(byte_count: int) -> tuple[int, ...]:
    if byte_count < 0:
        raise ValueError("CRC length cannot be negative")
    result = tuple(1 << bit for bit in range(32))
    matrix = (0xEDB88320, *(1 << bit for bit in range(31)))
    bits = byte_count * 8
    while bits:
        if bits & 1:
            result = tuple(apply(matrix, column) for column in result)
        matrix = tuple(apply(matrix, column) for column in matrix)
        bits >>= 1
    return result


@cache
def _byte_power(bit: int) -> tuple[int, ...]:
    if bit == 0:
        return shift_matrix(1)
    previous = _byte_power(bit - 1)
    return tuple(apply(previous, column) for column in previous)


def shift(value: int, byte_count: int) -> int:
    """Shift one CRC value without composing a new matrix for every distance."""
    if not 0 <= byte_count < 2**64:
        raise ValueError("CRC shift requires a nonnegative 64-bit byte count")
    bit = 0
    while byte_count:
        if byte_count & 1:
            value = apply(_byte_power(bit), value)
        bit += 1
        byte_count >>= 1
    return value
