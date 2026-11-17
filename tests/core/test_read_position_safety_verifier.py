"""Independent scalar checks for batched original-coordinate reconciliation."""

import random
from array import array

import pytest

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.devices import ReadBlock
from openaudiocopy.core.extraction.secure.fragments import (
    DELETED,
    UNAVAILABLE,
    UNKNOWN,
    PairMapping,
)
from openaudiocopy.core.extraction.secure.read_positions import (
    OrderedReadPositions,
    _merge_positions,
    _offset,
    capture_positions,
)
from openaudiocopy.core.extraction.secure.start_alignment import word_read
from openaudiocopy.core.models.units import SectorAddress


def _scalar_offset(row: array[int], words: int) -> tuple[bool, int | None]:
    located = [
        (index, value)
        for index, value in enumerate(row)
        if value not in (UNKNOWN, UNAVAILABLE)
    ]
    if any(value < 0 or value >= words for _, value in located):
        return False, None
    shifts = {value - index for index, value in located}
    if len(shifts) > 1:
        return False, None
    offset = next(iter(shifts)) if shifts else None
    for index, value in enumerate(row):
        if value == UNAVAILABLE and (offset is None or index + offset in range(words)):
            return False, None
    return True, offset


def _scalar_merge(
    left: OrderedReadPositions, right: OrderedReadPositions, blocks: list[ReadBlock]
) -> dict[int, array[int]] | None:
    count = max(left.word_count, right.word_count)
    result = {}
    added = False
    for block in blocks:
        assert block.acquisition_id is not None
        a = left.rows.get(block.acquisition_id, array("i", [UNKNOWN]) * left.word_count)
        b = right.rows.get(
            block.acquisition_id, array("i", [UNKNOWN]) * right.word_count
        )
        valid_a, offset_a = _scalar_offset(a, len(block.pcm) // 2)
        valid_b, offset_b = _scalar_offset(b, len(block.pcm) // 2)
        if (
            not valid_a
            or not valid_b
            or (offset_a is not None and offset_b is not None and offset_a != offset_b)
        ):
            return None
        output = array("i", a)
        output.extend([UNKNOWN] * (count - len(output)))
        for index, value in enumerate(b):
            old = output[index]
            if value == UNKNOWN:
                continue
            if old == UNKNOWN:
                output[index] = value
                added = True
            elif old != value:
                return None
        result[block.acquisition_id] = output
    return result if added else None


def _row(length: int, shift: int, words: int, rng: random.Random) -> array[int]:
    return array(
        "i",
        (
            UNKNOWN
            if rng.randrange(5) == 0
            else index + shift
            if 0 <= index + shift < words
            else UNAVAILABLE
            for index in range(length)
        ),
    )


@pytest.mark.parametrize("seed", range(96))
def test_unequal_multi_original_prefixes_equal_scalar_merge_without_aliases(
    seed: int,
) -> None:
    rng = random.Random(86221 + seed)
    sizes = [1, 31, 1023, 1024, 1025, 2049, 3000, 4097]
    left_count = sizes[seed % len(sizes)]
    right_count = sizes[(seed // len(sizes) + seed) % len(sizes)]
    words = max(left_count, right_count) + 20
    blocks = [
        ReadBlock("disc", SectorAddress(20), bytes(words * 2), index + 1, True)
        for index in range(3)
    ]
    left_rows = {}
    right_rows = {}
    for block in blocks:
        assert block.acquisition_id is not None
        shift = rng.choice([-17, -1, 0, 1, 17])
        left_rows[block.acquisition_id] = _row(left_count, shift, words, rng)
        right_rows[block.acquisition_id] = _row(
            right_count, shift + int(seed % 11 == 0), words, rng
        )
    if seed % 7 == 0:
        left_rows.pop(2)
    if seed % 9 == 0:
        right_rows.pop(3)
    if seed % 4 == 0:
        right_rows[1][rng.randrange(right_count)] = rng.choice(
            [DELETED, -4, 2**31 - 1, -(2**31), UNKNOWN, UNAVAILABLE]
        )
    left = OrderedReadPositions(0, left_count, left_rows, tuple(blocks))
    right = OrderedReadPositions(0, right_count, right_rows, tuple(blocks))
    frozen = [
        [row.tobytes() for row in snapshot.rows.values()] for snapshot in (left, right)
    ]
    expected = _scalar_merge(left, right, blocks)
    actual = _merge_positions(left, right, blocks, CancellationToken())
    assert (actual.rows if actual is not None else None) == expected
    if actual is not None:
        assert actual.word_count == max(left_count, right_count)
        for row in actual.rows.values():
            row[0] = 99
    assert frozen == [
        [row.tobytes() for row in snapshot.rows.values()] for snapshot in (left, right)
    ]


@pytest.mark.parametrize("seed", range(80))
def test_cropped_capture_preserves_scalar_bounds_markers_and_flags(seed: int) -> None:
    rng = random.Random(119441 + seed)
    count = [1, 31, 1023, 1024, 1025, 2049, 4097, 96000][seed % 8]
    crop = rng.choice([0, 1, 31, 1023])
    original_words = (count + crop + 33) // 2 * 2
    pcm = bytes(original_words * 2)
    masks = bytes(int(index % 7 == 0) for index in range(original_words // 2))
    block = ReadBlock("disc", SectorAddress(5), pcm, 1, True, masks)
    read = word_read(block, crop)
    shift = rng.choice([-31, -1, 0, 1, 31])
    origin = _row(count, shift, read.words, rng)
    if seed % 4 == 0:
        origin[rng.randrange(count)] = rng.choice(
            [read.words, 2**31 - 1, -(2**31), DELETED, -4]
        )
    mapping = PairMapping(array("i", range(read.words)), {}, 0)
    before = origin.tobytes()
    expected = None
    if not any(value >= read.words for value in origin):
        translated = array(
            "i", (value + crop if value >= 0 else value for value in origin)
        )
        if _scalar_offset(translated, original_words)[0]:
            expected = translated
    actual = capture_positions(
        [block], (read,), [mapping], count, [origin], 0, count, CancellationToken()
    )
    assert (actual.rows[1] if actual is not None else None) == expected
    assert origin.tobytes() == before
    if actual is not None:
        actual.rows[1][0] = 55
        assert origin.tobytes() == before


class StopAtCheck(CancellationToken):
    def __init__(self, stop: int) -> None:
        super().__init__()
        self.calls = 0
        self.stop = stop

    def check(self) -> None:
        self.calls += 1
        if self.calls == self.stop:
            self.cancel()
        super().check()


@pytest.mark.parametrize("stop", [2, 4, 7, 10, 13, 15, 16, 22, 23, 24, 25, 26])
def test_cancelled_merge_never_mutates_saved_coordinate_rows(stop: int) -> None:
    count = 4097
    block = ReadBlock("disc", SectorAddress(0), bytes(count * 2), 1, True)
    before = array("i", [UNKNOWN]) * count
    after = array("i", range(count))
    left = OrderedReadPositions(0, count, {1: before}, (block,))
    right = OrderedReadPositions(0, count, {1: after}, (block,))
    token = StopAtCheck(stop)
    with pytest.raises(JobCancelled):
        _merge_positions(left, right, [block], token)
    assert before == array("i", [UNKNOWN]) * count
    assert after == array("i", range(count))
    assert token.calls == stop


@pytest.mark.parametrize("words", [0, 1, 96000, 2**31, 2**32])
@pytest.mark.parametrize(
    "values",
    [
        [-(2**31)],
        [2**31 - 1],
        [UNKNOWN],
        [UNAVAILABLE],
        [UNKNOWN, 2**31 - 1],
        [0, UNAVAILABLE],
        [UNKNOWN, 0],
    ],
)
def test_offset_relative_arithmetic_does_not_wrap_at_integer_bounds(
    words: int, values: list[int]
) -> None:
    row = array("i", values)
    assert _offset(row, words, CancellationToken()) == _scalar_offset(row, words)
