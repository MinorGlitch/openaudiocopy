from dataclasses import replace

import pytest
from support.comparison import blocks, pcm

from openaudiocopy.core.comparison.model import (
    CompareOptions,
    DifferenceKind,
    OffsetStatus,
)
from openaudiocopy.core.comparison.offsets import detect_offset
from openaudiocopy.core.comparison.scan import compare_pcm
from openaudiocopy.core.control import CancellationToken, JobCancelled


@pytest.mark.parametrize("chunk", [1, 17, 8192])
@pytest.mark.parametrize("fragment", [1, 3, 113, 32768])
def test_exact_frames_and_regions_do_not_depend_on_buffer_boundaries(
    chunk: int, fragment: int
) -> None:
    a = pcm(600)
    b = bytearray(a)
    for frame in (0, 16, 17, 18, 19, 598, 599):
        b[frame * 4 + 2] ^= 0x40
    result = compare_pcm(
        blocks(a, fragment),
        blocks(bytes(b), fragment + 2),
        600,
        600,
        CompareOptions(chunk_frames=chunk),
        CancellationToken(),
    )
    assert result.mismatched_frames == 7
    assert result.region_count == 3
    assert [(r.first.start, r.first.end) for r in result.regions if r.first] == [
        (0, 1),
        (16, 20),
        (598, 600),
    ]
    assert all(
        r.kind == DifferenceKind.DIFFERENT and r.first == r.second
        for r in result.regions
    )


@pytest.mark.parametrize("shift", [-4000, -37, 0, 47, 4000])
def test_global_offset_sign_and_exact_overlap(shift: int) -> None:
    data = pcm(14000)
    prefix = pcm(abs(shift), 99)
    a, b = (prefix + data, data) if shift < 0 else (data, prefix + data)
    options = CompareOptions(max_offset=4100)
    token = CancellationToken()
    offset = detect_offset(
        len(a) // 4,
        len(b) // 4,
        lambda s, n: a[s * 4 : (s + n) * 4],
        lambda s, n: b[s * 4 : (s + n) * 4],
        options,
        token,
    )
    assert offset.status == OffsetStatus.FOUND and offset.frames == shift
    result = compare_pcm(
        blocks(a, 111),
        blocks(b, 107),
        len(a) // 4,
        len(b) // 4,
        options,
        token,
        offset=shift,
    )
    assert result.compared_frames == 14000 and result.mismatched_frames == 0
    assert result.first_unmatched == max(0, -shift)
    assert result.second_unmatched == max(0, shift)
    assert result.identical is (shift == 0)


@pytest.mark.parametrize(
    "data", [bytes(4000 * 4), b"\x03\x05\x09\x07" * 4000, pcm(37) * 120]
)
def test_constant_and_periodic_audio_do_not_establish_an_offset(data: bytes) -> None:
    offset = detect_offset(
        len(data) // 4,
        len(data) // 4,
        lambda s, n: data[s * 4 : (s + n) * 4],
        lambda s, n: data[s * 4 : (s + n) * 4],
        CompareOptions(),
        CancellationToken(),
    )
    assert offset.status == OffsetStatus.INCONCLUSIVE and offset.frames is None
    exact = compare_pcm(
        [data],
        [data],
        len(data) // 4,
        len(data) // 4,
        CompareOptions(),
        CancellationToken(),
    )
    assert exact.identical


def test_shifted_damage_is_not_reported_as_matching_audio() -> None:
    a = pcm(18000)
    b = bytearray(pcm(47, 12) + a)
    b[(47 + 8000) * 4] ^= 1
    offset = detect_offset(
        18000,
        18047,
        lambda s, n: a[s * 4 : (s + n) * 4],
        lambda s, n: bytes(b[s * 4 : (s + n) * 4]),
        CompareOptions(),
        CancellationToken(),
    )
    assert offset.frames == 47
    result = compare_pcm(
        [a], [bytes(b)], 18000, 18047, CompareOptions(), CancellationToken(), offset=47
    )
    assert not result.identical and result.mismatched_frames == 1
    bad = result.regions[1]
    assert bad.first and bad.first.start == 8000
    assert bad.second and bad.second.start == 8047


def test_result_limit_does_not_stop_measurement_or_hide_unmatched_tail() -> None:
    a = pcm(100)
    b = bytearray(a)
    for index in range(0, 100, 2):
        b[index * 4] ^= 1
    b.extend(b"\x01\x02\x03\x04")
    result = compare_pcm(
        [a],
        [bytes(b)],
        100,
        101,
        CompareOptions(max_regions=3, chunk_frames=7),
        CancellationToken(),
    )
    assert len(result.regions) == 3 and result.region_count == 51
    assert result.mismatched_frames == 50 and result.second_unmatched == 1


@pytest.mark.parametrize("tail", [b"", b"x", b"xyz", b"12345678"])
def test_declared_coverage_is_checked(tail: bytes) -> None:
    with pytest.raises(ValueError, match="declared length"):
        compare_pcm(
            [b"1234" + tail], [b"12345678"], 2, 2, CompareOptions(), CancellationToken()
        )


def test_cancellation_never_returns_a_completed_scan() -> None:
    token = CancellationToken()
    with pytest.raises(JobCancelled):
        compare_pcm(
            [pcm(1000)],
            [pcm(1000)],
            1000,
            1000,
            CompareOptions(chunk_frames=10),
            token,
            progress=lambda *_: token.cancel(),
        )


def test_offset_outside_limit_is_not_invented() -> None:
    a = pcm(8000)
    b = pcm(401, 99) + a
    options = replace(CompareOptions(), max_offset=400)
    result = detect_offset(
        8000,
        8401,
        lambda s, n: a[s * 4 : (s + n) * 4],
        lambda s, n: b[s * 4 : (s + n) * 4],
        options,
        CancellationToken(),
    )
    assert result.frames is None


@pytest.mark.parametrize("shift", [0, 47, 2351])
@pytest.mark.parametrize("damage", [False, True])
def test_short_excerpt_detects_same_offset_in_either_selection_order(
    shift: int, damage: bool
) -> None:
    long = pcm(441000)
    excerpt = bytearray(long[: 44100 * 4])
    if damage:
        excerpt[2000:2016] = bytes(16)
    short = pcm(shift, seed=9) + excerpt
    for first, second, expected in ((long, short, shift), (short, long, -shift)):
        result = detect_offset(
            len(first) // 4,
            len(second) // 4,
            lambda s, n, data=first: data[s * 4 : (s + n) * 4],
            lambda s, n, data=second: data[s * 4 : (s + n) * 4],
            CompareOptions(),
            CancellationToken(),
        )
        assert result.status == OffsetStatus.FOUND
        assert result.frames == expected


def test_repeated_window_remains_ambiguous_in_either_order() -> None:
    phrase = pcm(800)
    long = phrase * 30
    short = pcm(47, seed=9) + phrase * 6
    for first, second in ((long, short), (short, long)):
        result = detect_offset(
            len(first) // 4,
            len(second) // 4,
            lambda s, n, data=first: data[s * 4 : (s + n) * 4],
            lambda s, n, data=second: data[s * 4 : (s + n) * 4],
            CompareOptions(),
            CancellationToken(),
        )
        assert result.status == OffsetStatus.INCONCLUSIVE


@pytest.mark.parametrize("damage", [False, True])
def test_damage_cannot_resolve_a_repeated_alignment_by_discarding_alternatives(
    damage: bool,
) -> None:
    phrase = b"".join(i.to_bytes(4, "little") for i in range(1, 1470))
    audio = (phrase * 7)[: 9220 * 4]
    first = pcm(301, seed=9) + audio
    second = bytearray(audio)
    if damage:
        for frame in (8969, 4714):
            second[frame * 4] ^= 1
    second = bytes(second)
    for a, b in ((first, second), (second, first)):
        result = detect_offset(
            len(a) // 4,
            len(b) // 4,
            lambda s, n, data=a: data[s * 4 : (s + n) * 4],
            lambda s, n, data=b: data[s * 4 : (s + n) * 4],
            CompareOptions(),
            CancellationToken(),
        )
        assert result.status == OffsetStatus.INCONCLUSIVE
        assert result.frames is None
