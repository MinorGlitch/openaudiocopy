"""Independent ordering diagnostics must not choose a different PCM result."""

import random
import struct
from array import array
from dataclasses import replace

import pytest

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import ReadBlock
from openaudiocopy.core.extraction.secure import fragments
from openaudiocopy.core.extraction.secure.fragments import WordRead, map_from_fragment
from openaudiocopy.core.extraction.secure.ordering_evidence import (
    frame_ordering_conflicts,
    project_ordering_conflicts,
)
from openaudiocopy.core.extraction.secure.reconstruction import reconstruct
from openaudiocopy.core.models.units import (
    SampleFramePosition,
    SampleRange,
    SectorAddress,
)


def _read(values: list[int], identity: int) -> WordRead:
    return WordRead(
        acquisition_id=identity,
        read_start=0,
        word_offset=0,
        pcm=struct.pack(f"<{len(values)}H", *values),
        flags=bytes(len(values)),
    )


@pytest.mark.parametrize("length", [48, 80, 120])
@pytest.mark.parametrize("shift", [1, 2, 4])
@pytest.mark.parametrize("wrong_reads", [7, 9])
@pytest.mark.parametrize("reverse", [False, True])
def test_current_compensated_slip_majority_retains_ordering_uncertainty(
    monkeypatch: pytest.MonkeyPatch,
    length: int,
    shift: int,
    wrong_reads: int,
    reverse: bool,
) -> None:
    values = random.Random(771 + length).sample(range(1, 65535), 1764)
    shifted = values.copy()
    shifted[220 : 220 + length] = (
        values[220 + shift : 220 + length] + values[220 + length - shift : 220 + length]
    )
    clean, damaged = _read(values, 1).pcm, _read(shifted, 2).pcm
    blocks = [
        ReadBlock(
            media_id="ordering-evidence-verifier",
            start=SectorAddress(0),
            pcm=damaged if index < wrong_reads else clean,
            acquisition_id=index + 1,
            fresh=True,
        )
        for index in range(16)
    ]
    if reverse:
        blocks.reverse()
    originals = tuple(blocks)
    wanted = SampleRange(SampleFramePosition(0), SampleFramePosition(588))

    with monkeypatch.context() as diagnostic_disabled:
        diagnostic_disabled.setattr(fragments, "_competing_order", lambda *args: False)
        baseline = reconstruct(blocks, wanted, None, 6, CancellationToken())
    actual = reconstruct(blocks, wanted, None, 6, CancellationToken())

    pcm = actual.agreement.pcm
    assert pcm is not None
    assert pcm == (damaged if wrong_reads == 9 else clean)[:2352]
    assert replace(
        actual, agreement=replace(actual.agreement, ordering_conflicts=())
    ) == (
        replace(baseline, agreement=replace(baseline.agreement, ordering_conflicts=()))
    )
    assert actual.agreement.ordering_conflicts
    for frame in range(588):
        if pcm[frame * 4 : frame * 4 + 4] != clean[frame * 4 : frame * 4 + 4]:
            assert any(
                span.start <= frame < span.end
                for span in actual.agreement.ordering_conflicts
            )
    assert tuple(blocks) == originals


def test_ordinary_equal_length_substitution_path_retains_competing_order() -> None:
    values = random.Random(2019).sample(range(1, 30000), 600)
    changed = values.copy()
    changed[100:148] = list(range(50000, 50048))
    changed[116:132] = values[120:136]

    mapped = fragments.map_read(
        _read(values, 1), _read(changed, 2), CancellationToken()
    )

    assert list(mapped.positions[116:120]) == [116, 117, 118, 119]
    assert any(first <= 100 and end >= 132 for first, end in mapped.ordering_conflicts)


@pytest.mark.parametrize("case", ["single_word", "periodic", "c2", "duplicate_key"])
def test_weak_or_ambiguous_matching_is_not_positive_ordering_evidence(
    case: str,
) -> None:
    values = random.Random(2019).sample(range(1, 30000), 600)
    changed = values.copy()
    changed[100:148] = list(range(50000, 50048))
    if case == "single_word":
        changed[116] = values[120]
    elif case == "periodic":
        values = [index % 7 for index in range(600)]
        changed = values.copy()
        changed[100] = 50000
    else:
        changed[116:132] = values[120:136]
        if case == "duplicate_key":
            changed[170:186] = values[120:136]
    reference, observed = _read(values, 1), _read(changed, 2)
    if case == "c2":
        flags = bytearray(observed.flags)
        flags[116:132] = bytes([1]) * 16
        observed = replace(observed, flags=bytes(flags))

    assert not fragments._competing_order(
        reference, observed, 100, 100, CancellationToken()
    )


@pytest.mark.parametrize("reverse", [False, True])
def test_reverse_fragment_mapping_keeps_original_reference_word_bounds(
    reverse: bool,
) -> None:
    values = random.Random(3901).sample(range(1, 30000), 1200)
    changed = values.copy()
    for first in (220, 700):
        changed[first : first + 48] = (
            values[first + 2 : first + 48] + values[first + 46 : first + 48]
        )
    reference, observed = _read(values, 1), _read(changed, 2)
    if reverse:
        reference, observed = observed, reference

    mapped = map_from_fragment(reference, observed, 500, 500, CancellationToken())

    for word in (220, 700):
        assert any(first <= word < end for first, end in mapped.ordering_conflicts)
    assert all(
        0 <= first < end <= reference.words for first, end in mapped.ordering_conflicts
    )


@pytest.mark.parametrize(
    ("origins", "ranges", "output_words", "expected"),
    [
        ([0, 1, -1, -1, 2, 3], ((2, 3),), 6, ((2, 5),)),
        ([0, 1, 4, 5], ((2, 4),), 4, ((1, 3),)),
        ([2, 3, 4, 5], ((0, 2),), 4, ((0, 1),)),
        ([-2, -2, 2, 3], ((2, 3),), 4, ((0, 3),)),
        ([0, 1, 2], ((4, 6),), 8, ((3, 8),)),
        ([0, 2, 1, 3], ((1, 2),), 4, ((0, 4),)),
        ([], ((2, 4),), 8, ((0, 8),)),
    ],
)
def test_projection_covers_unrepresented_slots_and_unfinished_ordering(
    origins: list[int],
    ranges: tuple[tuple[int, int], ...],
    output_words: int,
    expected: tuple[tuple[int, int], ...],
) -> None:
    assert (
        project_ordering_conflicts(
            array("i", origins), ranges, output_words, CancellationToken()
        )
        == expected
    )


def test_projection_rounds_stereo_frames_outward_after_leading_context() -> None:
    result = frame_ordering_conflicts(
        array("i", [0, 1, -1, 2, 3, 4, 5]),
        ((2, 3),),
        first_word=1,
        wanted=SampleRange(SampleFramePosition(100), SampleFramePosition(103)),
        cancel=CancellationToken(),
    )

    assert result == (SampleRange(SampleFramePosition(0), SampleFramePosition(2)),)


def test_outside_evidence_is_not_attached_to_a_fully_ordered_tail() -> None:
    result = frame_ordering_conflicts(
        array("i", range(1600)),
        ((1500, 1600),),
        first_word=0,
        wanted=SampleRange(SampleFramePosition(0), SampleFramePosition(588)),
        cancel=CancellationToken(),
    )

    assert not result


def test_evidence_before_requested_leading_context_is_clipped() -> None:
    result = frame_ordering_conflicts(
        array("i", range(2, 128)),
        ((0, 2),),
        first_word=32,
        wanted=SampleRange(SampleFramePosition(0), SampleFramePosition(32)),
        cancel=CancellationToken(),
    )

    assert not result
