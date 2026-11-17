"""Deterministic omissions/repetitions in a virtual device's sample stream."""

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class SampleSlip:
    """Edit at an original-source 16-bit word position, before earlier edits.

    Removal skips words. Repetition inserts a second copy of the following
    words. Odd counts deliberately change the returned stereo channel phase.
    """

    word: int
    remove: int = 0
    repeat: int = 0

    def __post_init__(self) -> None:
        if (
            self.word < 0
            or self.remove < 0
            or self.repeat < 0
            or bool(self.remove) == bool(self.repeat)
        ):
            raise ValueError(
                "A sample slip needs a nonnegative position and one positive edit"
            )


def apply_slips(
    pcm: bytes,
    flags: bytes,
    slips: tuple[SampleSlip, ...],
    frames: int,
) -> tuple[bytes, bytearray]:
    """Keep packet length fixed; propagate C2 through original word positions."""
    positions: list[int] = []
    cursor = 0

    for slip in sorted(slips, key=lambda slip: slip.word):
        if (
            slip.word < cursor
            or slip.word + max(slip.remove, slip.repeat) > len(pcm) // 2
        ):
            raise ValueError("Sample slips overlap or exceed source audio")

        positions.extend(range(cursor, slip.word))

        if slip.repeat:
            positions.extend(range(slip.word, slip.word + slip.repeat))

        cursor = slip.word + slip.remove

    positions.extend(range(cursor, len(pcm) // 2))
    positions = positions[: frames * 2]
    if len(positions) != frames * 2:
        raise ValueError("Omitted samples require more original source audio")

    result = b"".join(pcm[position * 2 : position * 2 + 2] for position in positions)
    word_masks = [
        (flags[position // 2] >> (2 if position % 2 == 0 else 0)) & 3
        for position in positions
    ]
    marked = bytearray(
        (word_masks[index] << 2) | word_masks[index + 1]
        for index in range(0, len(positions), 2)
    )
    return result, marked
