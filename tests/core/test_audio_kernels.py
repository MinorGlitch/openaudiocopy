"""Native arithmetic against readable oracles, including overflow and bad bounds."""

import random
import struct
from concurrent.futures import ThreadPoolExecutor

import pytest
from openaudiocopy_kernels import Syndromes, accuraterip, reference


@pytest.mark.parametrize("weight", [1, 2940, 2**30, 2**31 - 1024])
def test_weighted_sums_preserve_unsigned_overflow_and_chunking(weight: int) -> None:
    pcm = bytes.fromhex("ffffffff000000800000000001020304") * 256
    expected = reference.accuraterip(pcm, 0, 1024, weight)
    assert accuraterip(pcm, 0, 1024, weight) == expected

    low = folded = 0
    for first in range(0, 1024, 17):
        count = min(17, 1024 - first)
        a, b = accuraterip(pcm, first, count, weight + first)
        low += a
        folded += b
    assert (low & 0xFFFFFFFF, folded & 0xFFFFFFFF) == expected


@pytest.mark.parametrize("seed", range(8))
def test_selected_ar_window_matches_reference(seed: int) -> None:
    rng = random.Random(seed)
    pcm = rng.randbytes(4000)
    first = rng.randrange(1000)
    count = rng.randrange(1001 - first)
    weight = rng.randrange(1, 2**31 - count)
    assert accuraterip(pcm, first, count, weight) == reference.accuraterip(
        pcm, first, count, weight
    )


@pytest.mark.parametrize(
    ("pcm", "first", "count", "weight"),
    [
        (b"x", 0, 0, 1),
        (bytes(4), 2, 0, 1),
        (bytes(4), 0, 2, 1),
        (bytes(4), 0, 1, 0),
        (bytes(4), 0, 1, 2**31),
        (bytes(8), 0, 2, 2**31 - 1),
    ],
)
def test_ar_rejects_invalid_native_bounds(
    pcm: bytes, first: int, count: int, weight: int
) -> None:
    with pytest.raises(ValueError):
        accuraterip(pcm, first, count, weight)


@pytest.mark.parametrize("lanes", [1, 7, 11760])
@pytest.mark.parametrize("count", [0, 1, 8, 16])
def test_all_syndrome_lanes_match_packed_reference(lanes: int, count: int) -> None:
    native = Syndromes(lanes, count)
    expected = reference.Syndromes(lanes, count)
    rng = random.Random(251)
    for block in (bytes(lanes * 2), b"\xff\xff" * lanes, rng.randbytes(lanes * 2)):
        native.update(block)
        expected.update(block)
        for lane in range(lanes):
            assert native.column(lane) == expected.column(lane)


def test_every_field_word_at_every_root() -> None:
    # Exhaust the finite field, including reduction at its high bit.
    for start in range(0, 65536, 4096):
        pcm = b"".join(struct.pack("<H", v) for v in range(start, start + 4096))
        native = Syndromes(4096, 16)
        expected = reference.Syndromes(4096, 16)
        for block in (pcm, bytes(8192)):
            native.update(block)
            expected.update(block)
        for lane in range(4096):
            assert native.column(lane) == expected.column(lane)


@pytest.mark.parametrize(("lanes", "count"), [(0, 1), (11761, 1), (1, 17)])
def test_syndrome_allocations_are_bounded(lanes: int, count: int) -> None:
    with pytest.raises(ValueError):
        Syndromes(lanes, count)


def test_invalid_update_is_atomic_and_columns_are_bounded() -> None:
    state = Syndromes(2, 16)
    state.update(b"\x01\x02\x03\x04")
    previous = state.column(0)
    for pcm in (b"", b"x", bytes(6)):
        with pytest.raises(ValueError):
            state.update(pcm)
        assert state.column(0) == previous
    with pytest.raises(ValueError):
        state.column(2)


def test_mutable_buffers_cannot_change_during_gil_free_work() -> None:
    with pytest.raises(TypeError):
        accuraterip(bytearray(4), 0, 1, 1)  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        Syndromes(2, 1).update(bytearray(4))  # type: ignore[arg-type]


def test_one_accumulator_serializes_concurrent_updates() -> None:
    state = Syndromes(256, 16)
    expected = reference.Syndromes(256, 16)
    pcm = bytes(range(256)) * 2
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(state.update, [pcm] * 64))
    for _ in range(64):
        expected.update(pcm)
    assert [state.column(i) for i in range(256)] == [
        expected.column(i) for i in range(256)
    ]
