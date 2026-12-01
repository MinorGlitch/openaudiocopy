"""Representative parameter sets that keep every pair of values together once."""

from collections.abc import Sequence
from itertools import combinations, product


def all_pairs(*axes: Sequence[object]) -> list[tuple[object, ...]]:
    """Choose rows of the full grid until every value pair of two axes appears.

    Every value of every axis therefore appears too. The greedy choice is
    deterministic: among the remaining rows, the first that covers the most
    uncovered pairs is taken next.
    """
    rows = list(product(*axes))
    if len(axes) < 2:
        return rows

    def pairs(row: tuple[object, ...]) -> set[tuple[int, object, int, object]]:
        return {
            (first, row[first], second, row[second])
            for first, second in combinations(range(len(row)), 2)
        }

    uncovered = set().union(*(pairs(row) for row in rows))
    chosen: list[tuple[object, ...]] = []
    while uncovered:
        best = max(rows, key=lambda row: len(pairs(row) & uncovered))
        chosen.append(best)
        uncovered -= pairs(best)
        rows.remove(best)
    return chosen
