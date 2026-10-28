"""Original Python locator recurrence for native differential tests."""

from openaudiocopy.core.repair.ctdb.field import divide, multiply
from openaudiocopy.core.repair.ctdb.polynomial import trim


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
