"""Independent sparse-key coverage and repeated-audio ordering checks."""

import random
import struct
from dataclasses import replace

import pytest

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import ReadBlock
from openaudiocopy.core.extraction.secure.fragments import WordRead, _matching_pieces
from openaudiocopy.core.extraction.secure.reconstruction import reconstruct
from openaudiocopy.core.models.units import (
    SampleFramePosition,
    SampleRange,
    SectorAddress,
)


def _read(values: list[int], identity: int = 1) -> WordRead:
    return WordRead(
        acquisition_id=identity,
        read_start=0,
        word_offset=0,
        pcm=struct.pack(f"<{len(values)}H", *values),
        flags=bytes(len(values)),
    )


def _islands() -> tuple[WordRead, WordRead]:
    values = list(range(1, 301))
    values[101] = values[103] = 12345
    observed = [value + 32768 for value in values]
    for position in (*range(1, 64, 2), 101, 103):
        observed[position] = values[position]
    return _read(values), _read(observed, 2)


def test_equal_repeated_positions_do_not_hide_32_unique_clean_islands() -> None:
    reference, observed = _islands()

    pieces = _matching_pieces(reference, observed, 0, 0, CancellationToken())

    assert pieces == [(position, position) for position in range(1, 64, 2)]
    assert (101, 101) not in pieces and (103, 103) not in pieces


@pytest.mark.parametrize("marked", ["reference", "observed"])
def test_repeated_positions_cannot_replace_a_missing_clean_unique_word(
    marked: str,
) -> None:
    reference, observed = _islands()
    flags = bytearray(300)
    flags[1] = 1
    if marked == "reference":
        reference = replace(reference, flags=bytes(flags))
    else:
        observed = replace(observed, flags=bytes(flags))

    assert not _matching_pieces(reference, observed, 0, 0, CancellationToken())


@pytest.mark.parametrize(
    "fault", ["extra_copy", "missing_copy", "moved_copy", "unique_shift"]
)
def test_changed_key_occurrences_still_contradict_sparse_nominal_alignment(
    fault: str,
) -> None:
    reference, observed = _islands()
    values = list(struct.unpack(f"<{observed.words}H", observed.pcm))
    if fault == "extra_copy":
        values[105] = 12345
    elif fault == "missing_copy":
        values[103] = 50000
    elif fault == "moved_copy":
        values[103], values[105] = 50000, 12345
    else:
        values[120] = 120

    assert not _matching_pieces(reference, _read(values, 2), 0, 0, CancellationToken())


@pytest.mark.parametrize("seed", [75192, 84317, 91024])
@pytest.mark.parametrize("shift", [1, 2])
@pytest.mark.parametrize("reverse", [False, True])
def test_repeated_motif_and_compensated_slip_never_accept_displaced_audio(
    seed: int,
    shift: int,
    reverse: bool,
) -> None:
    values = random.Random(seed).sample(range(1, 30000), 1400)
    values[160:280] = [101, 202, 303, 404] * 30
    values[209], values[241] = 30201, 30202
    expected = _read(values).pcm
    blocks = []
    for index in range(16):
        changed = values.copy()
        if index >= 7:
            changed[198:250] = changed[198 + shift : 250] + changed[250 - shift : 250]
            for position in range(144 + index % 3, 400, 24):
                changed[position] ^= 0x8000
        blocks.append(
            ReadBlock(
                media_id="independent-repeated-key-slip",
                start=SectorAddress(0),
                pcm=_read(changed).pcm,
                acquisition_id=index + 1,
                fresh=True,
            )
        )
    if reverse:
        blocks.reverse()
    before = tuple(blocks)
    wanted = SampleRange(SampleFramePosition(0), SampleFramePosition(588))

    result = reconstruct(blocks, wanted, None, 6, CancellationToken())

    assert tuple(blocks) == before
    for part in result.agreement.confirmed:
        assert part.pcm == expected[part.start * 4 : (part.start + part.frames) * 4]
    originals = {block.acquisition_id: block for block in blocks}
    for span in result.sources:
        assert len({source.acquisition_id for source in span.observations}) >= 6
        for source in span.observations:
            offset = source.word_offset * 2
            assert (
                originals[source.acquisition_id].pcm[
                    offset : offset + span.source.frames * 4
                ]
                == expected[span.source.start * 4 : span.source.end * 4]
            )


def test_finer_unique_islands_preserve_a_previously_unique_two_word_match() -> None:
    values = list(range(1, 401))
    values[52] = values[120] = 12000
    changed = [value + 32768 for value in values]
    for start in range(1, 126, 4):
        changed[start : start + 2] = values[start : start + 2]
    for start in (52, 120):
        changed[start : start + 2] = values[start : start + 2]
    reference, observed = _read(values), _read(changed, 2)

    pieces = _matching_pieces(reference, observed, 0, 0, CancellationToken())

    # Both pairs have unique positions, although their first word is repeated.
    # A qualified finer search must not remove a longer established match.
    assert (52, 52) in pieces
    assert (120, 120) in pieces
    assert all(left == right for left, right in pieces)
    assert (51, 51) not in pieces
