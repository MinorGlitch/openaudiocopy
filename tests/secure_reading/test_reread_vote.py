"""Value selection among repeated reads of one block."""

import random

import pytest

from openaudiocopy.core.extraction.secure.vote import select_audio

SECTOR = 2352


def audio(seed: int, sectors: int = 4) -> bytes:
    return random.Random(seed).randbytes(sectors * SECTOR)


def with_bytes(pcm: bytes, changes: dict[int, int]) -> bytes:
    data = bytearray(pcm)
    for offset, value in changes.items():
        data[offset] = value
    return bytes(data)


def unmasked(reads: list[bytes]) -> list[bytes | None]:
    return [None] * len(reads)


def suspicious_frames(mask: bytes) -> list[int]:
    return [frame for frame, value in enumerate(mask) if value]


def test_ten_of_sixteen_identical_reads_confirm_every_frame() -> None:
    truth = audio(1)
    damaged = [with_bytes(truth, {40 + n: 0xFF ^ truth[40 + n]}) for n in range(6)]
    reads = damaged + [truth] * 10

    selected = select_audio(reads, unmasked(reads))

    assert selected.pcm == truth
    assert selected.confirmed


def test_nine_of_sixteen_is_not_a_clear_majority() -> None:
    truth = audio(2)
    wrong = with_bytes(truth, {100: truth[100] ^ 0x01})
    reads = [truth] * 9 + [wrong] * 7

    selected = select_audio(reads, unmasked(reads))

    # The frame is still written with the more common value, but not as clean.
    assert selected.pcm == truth
    assert suspicious_frames(selected.suspicious) == [25]


def test_errors_in_different_bytes_of_a_frame_are_recovered_bytewise() -> None:
    truth = audio(3)
    # No read of frame 50 is whole in more than eight reads, yet every byte is.
    reads = [
        with_bytes(truth, {200 + n % 4: truth[200 + n % 4] ^ 0x55}) for n in range(16)
    ]

    selected = select_audio(reads, unmasked(reads))

    assert selected.pcm == truth
    assert suspicious_frames(selected.suspicious) == [50]


def test_bytes_without_a_majority_are_voted_bit_by_bit() -> None:
    truth = audio(4)
    correct = truth[300]
    # Three values share the byte. Each wrong value flips a different bit, so
    # every bit of the correct byte still has at least eleven of sixteen votes.
    reads = (
        [truth] * 6
        + [with_bytes(truth, {300: correct ^ 0x01})] * 5
        + [with_bytes(truth, {300: correct ^ 0x80})] * 5
    )

    selected = select_audio(reads, unmasked(reads))

    assert selected.pcm == truth
    assert suspicious_frames(selected.suspicious) == [75]


def test_a_set_bit_wins_an_even_split() -> None:
    truth = with_bytes(audio(5), {8: 0x00})
    reads = [truth] * 8 + [with_bytes(truth, {8: 0x10})] * 8

    selected = select_audio(reads, unmasked(reads))

    assert selected.pcm[8] == 0x10
    assert suspicious_frames(selected.suspicious) == [2]


def test_identical_reads_from_another_position_win_the_vote() -> None:
    truth = audio(6)
    elsewhere = audio(7)
    reads = [truth] * 7 + [elsewhere] * 9

    selected = select_audio(reads, unmasked(reads))

    # Voting cannot tell repeatable wrong audio from the right audio. The
    # reader's comparison with the preceding block is the check for that.
    assert selected.pcm == elsewhere
    assert selected.confirmed


def test_an_even_split_between_two_positions_confirms_nothing() -> None:
    truth = audio(13)
    reads = [audio(14)] * 8 + [truth] * 8

    selected = select_audio(reads, unmasked(reads))

    assert all(selected.suspicious)


def test_outlying_reads_leave_the_vote_when_a_group_remains() -> None:
    truth = audio(8)
    reads = [truth] * 9 + [audio(100 + n) for n in range(7)]

    selected = select_audio(reads, unmasked(reads))

    assert selected.pcm == truth
    assert selected.confirmed


def test_a_garbled_sector_does_not_spoil_the_rest_of_the_block() -> None:
    truth = audio(9)
    reads = [
        truth[:SECTOR] + audio(200 + n, sectors=1) + truth[2 * SECTOR :]
        for n in range(16)
    ]

    selected = select_audio(reads, unmasked(reads))

    # No two reads match closely as blocks, so all sixteen vote on each frame.
    frames = SECTOR // 4
    assert selected.pcm[:SECTOR] == truth[:SECTOR]
    assert selected.pcm[2 * SECTOR :] == truth[2 * SECTOR :]
    flagged = suspicious_frames(selected.suspicious)
    assert flagged and min(flagged) >= frames and max(flagged) < 2 * frames


def test_flagged_reads_leave_the_vote_while_enough_clean_reads_remain() -> None:
    truth = audio(10)
    wrong = with_bytes(truth, {400: truth[400] ^ 0x02})
    frames = len(truth) // 4
    flagged = bytes(1 if frame == 100 else 0 for frame in range(frames))
    reads = [wrong] * 10 + [truth] * 6
    masks: list[bytes | None] = [flagged] * 10 + [None] * 6

    selected = select_audio(reads, masks)

    assert selected.pcm == truth
    assert selected.confirmed


def test_flagged_reads_vote_when_too_few_clean_reads_remain() -> None:
    truth = audio(11)
    wrong = with_bytes(truth, {400: truth[400] ^ 0x02})
    frames = len(truth) // 4
    flagged = bytes(1 if frame == 100 else 0 for frame in range(frames))
    reads = [wrong] * 11 + [truth] * 5
    masks: list[bytes | None] = [flagged] * 11 + [None] * 5

    selected = select_audio(reads, masks)

    assert selected.pcm == wrong
    assert selected.confirmed


def test_fewer_than_six_reads_confirm_nothing() -> None:
    truth = audio(12)
    reads = [truth] * 5

    selected = select_audio(reads, unmasked(reads))

    assert selected.pcm == truth
    assert all(selected.suspicious)


@pytest.mark.parametrize(
    ("reads", "masks"),
    [
        ([], []),
        ([b"\0" * 8], []),
        ([b"\0" * 8, b"\0" * 4], [None, None]),
        ([b"\0" * 6], [None]),
        ([b"\0" * 8], [b"\0"]),
    ],
)
def test_malformed_input_is_rejected(
    reads: list[bytes], masks: list[bytes | None]
) -> None:
    with pytest.raises(ValueError, match="Voting|C2 mask"):
        select_audio(reads, masks)
