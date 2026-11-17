"""Detached matches cannot conceal an unrepresented loss of sample words."""

import random
import struct

import pytest

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import ReadBlock
from openaudiocopy.core.extraction.secure.fragments import MAX_SKIP_WORDS
from openaudiocopy.core.extraction.secure.reconstruction import reconstruct
from openaudiocopy.core.models.units import (
    SampleFramePosition,
    SampleRange,
    SectorAddress,
)

WANTED = SampleRange(SampleFramePosition(0), SampleFramePosition(588))


def _reads(omitted: int, variation: str) -> tuple[bytes, list[ReadBlock]]:
    rng = random.Random(318831)
    original = [rng.randrange(65536) for _ in range(16 * 1176)]
    expected = struct.pack(f"<{len(original)}H", *original)
    reads = []

    for index in range(16):
        start = 100 + index % 8 * 100
        words = original[:start] + original[start + omitted :]
        if variation == "changed_template" and index == 4:
            words[550] ^= 0x57
        elif variation == "unique_reads":
            # The flaw must not be masked merely by excluding exact duplicates.
            words[2500 + index * 2] ^= 0x57

        pcm = struct.pack("<3528H", *words[:3528])
        flags = None
        if variation == "c2":
            marked = bytearray(len(pcm) // 4)
            marked[1250 + index : 1252 + index] = b"\x0f\x0f"
            flags = bytes(marked)

        reads.append(
            ReadBlock(
                media_id="detached-slip-review",
                start=SectorAddress(0),
                pcm=pcm,
                acquisition_id=index + 1,
                fresh=True,
                c2_masks=flags,
            )
        )

    return expected, reads


@pytest.mark.parametrize("omitted", [MAX_SKIP_WORDS + 1, MAX_SKIP_WORDS + 2, 96])
@pytest.mark.parametrize(
    "variation", ["unchanged", "changed_template", "unique_reads", "c2"]
)
@pytest.mark.parametrize("reverse", [False, True])
def test_detached_suffix_does_not_turn_unrepresented_omissions_into_audio(
    omitted: int, variation: str, reverse: bool
) -> None:
    expected, reads = _reads(omitted, variation)
    if reverse:
        reads.reverse()
    original = tuple(reads)

    result = reconstruct(reads, WANTED, None, 6, CancellationToken())

    assert result.ordering_required
    assert result.agreement.pcm is None
    assert tuple(reads) == original
    assert all(
        part.pcm == expected[part.start * 4 : (part.start + part.frames) * 4]
        for part in result.agreement.confirmed
    )
