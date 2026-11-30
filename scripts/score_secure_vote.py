"""Score the secure reader's vote on synthetic fault patterns.

Every case gives the vote sixteen reads of known audio, damaged in one way.
The table counts frames by whether the vote confirmed them and whether the
delivered value is right. A confirmed wrong frame is the outcome to avoid;
only repeatable wrong data can produce one, and no vote can detect that.

The inputs are synthetic: correctly positioned reads without C2 flags. The
result describes the vote, not a drive.
"""

import argparse
import random
import struct
from collections.abc import Sequence

from openaudiocopy.core.extraction.secure.vote import select_audio

READS = 16
FAMILIES = (
    "clean",
    "independent_bits",
    "independent_bytes",
    "independent_bursts",
    "split_byte_errors",
    "split_bit_errors",
    "wrong_in_most_reads",
    "wrong_in_every_read",
    "unobserved_byte_majority",
    "unobserved_bit_majority",
    "half_tie",
)


def damaged_frame(
    family: str,
    value: int,
    *,
    frame: int,
    read: int,
    frames: int,
    seed: int,
    randomizer: random.Random,
) -> int:
    if family == "clean":
        return value
    if family == "independent_bits":
        return value ^ sum((randomizer.random() < 0.03) << bit for bit in range(32))
    if family == "independent_bytes":
        for byte in range(4):
            if randomizer.random() < 0.12:
                value ^= randomizer.randrange(1, 256) << (byte * 8)
        return value
    if family == "independent_bursts":
        if (frame - read * 17 - seed * 7) % frames < min(32, frames):
            value ^= randomizer.randrange(1, 1 << 32)
        return value
    if family == "split_byte_errors":
        return value ^ (randomizer.randrange(1, 256) << ((read % 4) * 8))
    if family == "split_bit_errors":
        return value ^ (1 << ((read + frame) % 32))
    if family == "wrong_in_most_reads":
        return value ^ (0x00810041 if read < READS * 37 // 64 else 0)
    if family == "wrong_in_every_read":
        return value ^ 0x00810041
    if family == "unobserved_byte_majority":
        return value ^ 0xFFFFFFFF ^ (randomizer.randrange(1, 256) << ((read % 4) * 8))
    if family == "unobserved_bit_majority":
        return value ^ 0xFFFFFFFF ^ (1 << ((read + frame) % 32))
    if family == "half_tie":
        return value ^ (0xFFFFFFFF if read < READS // 2 else 0)
    raise ValueError(f"Unknown fault family: {family}")


def make_case(family: str, seed: int, frames: int) -> tuple[list[int], list[bytes]]:
    randomizer = random.Random(918203 + seed)
    expected = [randomizer.getrandbits(32) for _ in range(frames)]

    reads = []
    for read in range(READS):
        damaged = [
            damaged_frame(
                family,
                value,
                frame=frame,
                read=read,
                frames=frames,
                seed=seed,
                randomizer=randomizer,
            )
            for frame, value in enumerate(expected)
        ]
        reads.append(struct.pack(f"<{frames}I", *damaged))
    return expected, reads


def score(family: str, seeds: int, frames: int) -> list[int]:
    """Count frames as confirmed right, confirmed wrong, suspicious right, wrong."""
    counts = [0, 0, 0, 0]

    for seed in range(seeds):
        expected, reads = make_case(family, seed, frames)
        selected = select_audio(reads, [None] * READS)
        delivered = struct.unpack(f"<{frames}I", selected.pcm)

        for value, reference, suspicious in zip(
            delivered, expected, selected.suspicious, strict=True
        ):
            counts[(2 if suspicious else 0) + (value != reference)] += 1

    return counts


def main(arguments: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--frames", type=int, default=256)
    parser.add_argument("--seeds", type=int, default=8)
    options = parser.parse_args(arguments)

    columns = ("confirmed right", "confirmed WRONG", "suspicious right", "wrong")
    print(f"{'fault pattern':28}" + "".join(f"{name:>18}" for name in columns))
    for family in FAMILIES:
        counts = score(family, options.seeds, options.frames)
        print(f"{family:28}" + "".join(f"{count:>18}" for count in counts))


if __name__ == "__main__":
    main()
