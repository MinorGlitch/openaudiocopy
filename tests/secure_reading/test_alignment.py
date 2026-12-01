"""Known audio is found in a shifted read, and a position is taken from trials."""

import random

import pytest

from openaudiocopy.core.extraction.secure.alignment import (
    NEAREST_FRAMES,
    SEARCH_FRAMES,
    TRIAL_FRAMES,
    audio_from,
    holds_position,
    locate,
    position_probe,
    start_position,
)

FRAME = 4
SECTOR = 588 * FRAME
# Audio of a disc, authored here and never taken from a read.
DISC = random.Random(1130).randbytes(40 * SECTOR)


def disc(first_frame: int, sectors: int) -> bytes:
    """Return what a command of some sectors holds when it begins at a frame."""
    return DISC[first_frame * FRAME : first_frame * FRAME + sectors * SECTOR]


def silence_then_audio(silent_frames: int, sectors: int) -> bytes:
    audio = bytes(silent_frames * FRAME) + DISC
    return audio[: sectors * SECTOR]


# A command asked for sectors 10 to 36. The two sectors from 12 on are known.
COMMAND_FRAME = 10 * 588
KNOWN = disc(12 * 588, 2)
EXPECTED = 2 * SECTOR


def test_known_audio_at_its_address_is_found_without_a_shift() -> None:
    found = locate(disc(COMMAND_FRAME, 26), KNOWN, EXPECTED)

    assert found.exact
    assert found.offset == EXPECTED
    assert found.shift_frames == 0


@pytest.mark.parametrize(
    "shift",
    [1, -1, 37, -212, SEARCH_FRAMES, -SEARCH_FRAMES, 588, -588, 1176, -1176],
)
def test_a_command_that_began_early_or_late_is_measured(shift: int) -> None:
    read = disc(COMMAND_FRAME + shift, 26)

    found = locate(read, KNOWN, EXPECTED)

    assert found.exact
    assert found.shift_frames == shift
    # The audio at the command's address begins this much sooner in the read.
    assert read[found.offset : found.offset + len(KNOWN)] == KNOWN
    assert found.offset == EXPECTED - shift * FRAME


def with_known_at(offsets: tuple[int, ...], known: bytes = KNOWN) -> bytes:
    """Return a read of other audio that holds known audio at some bytes."""
    read = bytearray(random.Random(4660).randbytes(26 * SECTOR))
    for offset in offsets:
        read[offset : offset + len(known)] = known
    return bytes(read)


def test_whole_sectors_are_tried_before_single_frames() -> None:
    # One known sector lies a sector back and again three frames on, which
    # would be the nearer place.
    known = KNOWN[:SECTOR]
    read = with_known_at((EXPECTED - SECTOR, EXPECTED + 3 * FRAME), known)

    assert locate(read, known, EXPECTED).offset == EXPECTED - SECTOR


def test_a_sector_back_is_tried_before_a_sector_on() -> None:
    read = with_known_at((EXPECTED + SECTOR, EXPECTED - SECTOR))

    assert locate(read, KNOWN, EXPECTED).offset == EXPECTED - SECTOR


def test_the_nearer_of_two_places_is_taken() -> None:
    # Two sectors of the known audio, three sectors apart, do not overlap.
    read = with_known_at((EXPECTED + 3 * SECTOR - 40 * FRAME, EXPECTED - 3 * FRAME))

    assert locate(read, KNOWN, EXPECTED).shift_frames == 3


def test_later_in_the_read_is_tried_before_as_far_earlier() -> None:
    # A repeating figure of sixteen frames lies eight frames either side.
    figure = random.Random(22).randbytes(16 * FRAME)
    known = figure * (2 * 588 // 16)
    read = bytearray(random.Random(4660).randbytes(26 * SECTOR))
    begin = EXPECTED - 8 * FRAME
    read[begin : begin + len(known) + 16 * FRAME] = known + figure

    found = locate(bytes(read), known, EXPECTED)

    assert found.exact
    assert found.offset == EXPECTED + 8 * FRAME


def test_audio_found_nowhere_gets_its_nearest_match() -> None:
    # One wrong byte keeps the known audio from being found anywhere.
    damaged = bytearray(disc(COMMAND_FRAME + 20, 26))
    damaged[EXPECTED] ^= 1
    read = bytes(damaged)

    found = locate(read, KNOWN, EXPECTED)

    assert not found.exact
    assert found.shift_frames == 20


def test_the_nearest_match_is_looked_for_close_by_only() -> None:
    damaged = bytearray(disc(COMMAND_FRAME + NEAREST_FRAMES + 1, 26))
    damaged[EXPECTED] ^= 1

    found = locate(bytes(damaged), KNOWN, EXPECTED)

    assert not found.exact
    assert abs(found.shift_frames) <= NEAREST_FRAMES


def test_audio_beyond_the_search_is_not_found() -> None:
    found = locate(disc(COMMAND_FRAME + SEARCH_FRAMES + 1, 26), KNOWN, EXPECTED)

    assert not found.exact


def test_a_command_that_began_after_the_known_audio_is_measured() -> None:
    # No sector could be read before the known audio, and the command began
    # thirty frames late: it lacks the first thirty frames of that audio.
    known = disc(10 * 588, 2)
    read = disc(10 * 588 + 30, 24)

    found = locate(read, known, 0)

    assert found.exact
    assert found.offset == -30 * FRAME
    assert found.shift_frames == 30
    # What the command lacks is taken from the known audio.
    assert audio_from(read, found.offset, 22 * SECTOR, known) == disc(10 * 588, 22)


def test_audio_is_cut_from_where_it_was_found() -> None:
    read = disc(COMMAND_FRAME - 5, 26)

    assert audio_from(read, 5 * FRAME, 4 * SECTOR, b"") == disc(COMMAND_FRAME, 4)


def test_a_command_that_ends_before_its_audio_does_is_incomplete() -> None:
    read = disc(COMMAND_FRAME, 4)

    assert audio_from(read, FRAME, 4 * SECTOR, b"") is None


def test_a_late_command_is_incomplete_without_known_audio_for_its_beginning() -> None:
    read = disc(COMMAND_FRAME + 30, 4)

    assert audio_from(read, -30 * FRAME, 4 * SECTOR, disc(COMMAND_FRAME, 1)[:8]) is None


def test_silence_and_a_repeated_value_show_no_position() -> None:
    assert not holds_position(b"")
    assert not holds_position(bytes(2 * SECTOR))
    assert not holds_position(b"\x12\x34\x56\x78" * 1176)
    assert holds_position(bytes(2 * SECTOR - FRAME) + b"\x00\x00\x00\x01")


def test_trials_are_compared_by_the_audio_after_the_first_change() -> None:
    # Audio from the first frame on: the second and third sectors.
    assert position_probe(disc(0, 10)) == slice(SECTOR, 3 * SECTOR)

    # Silence until the last frame of the fourth sector.
    read = silence_then_audio(4 * 588 - 1, 10)
    assert position_probe(read) == slice(4 * SECTOR, 6 * SECTOR)


def test_audio_that_begins_late_in_a_read_leaves_a_shorter_probe() -> None:
    # The change lies in the eighth of ten sectors. One sector stays free
    # after the probe for a trial that began late.
    read = silence_then_audio(7 * 588 + 100, 10)

    assert position_probe(read) == slice(8 * SECTOR, 9 * SECTOR)


def test_audio_that_changes_nowhere_or_too_late_needs_no_position() -> None:
    assert position_probe(bytes(10 * SECTOR)) is None
    assert position_probe(silence_then_audio(8 * 588 + 100, 10)) is None


PROBE = slice(SECTOR, 3 * SECTOR)
FIRST_READ_FRAME = 10 * 588


def position_of(trial_offsets: tuple[int | None, ...]) -> tuple[int, bytes]:
    """Take a position from trials that began some frames after the first read."""
    trials = [
        None if offset is None else disc(FIRST_READ_FRAME + offset, 8)
        for offset in trial_offsets
    ]
    position = start_position(disc(FIRST_READ_FRAME, 8), trials, PROBE)

    assert position.trial_offsets == trial_offsets
    return position.offset_frames, position.pcm


def test_the_position_is_the_mean_of_where_the_trials_began() -> None:
    offsets = (4, 4, 4, 4, 8, 8, 8, 8, -2, -2, -2, -2, 6, 6, 6, 6)

    mean, pcm = position_of(offsets)

    assert mean == 4
    # The audio from the position on, as the first read holds it.
    assert pcm == disc(FIRST_READ_FRAME + 4, 8)[: len(pcm)]
    assert len(pcm) == 8 * SECTOR - 4 * FRAME


@pytest.mark.parametrize(
    ("total", "mean"),
    [(7, 0), (8, 1), (23, 1), (24, 2), (-7, 0), (-8, -1), (-24, -2)],
)
def test_the_mean_is_rounded_with_halves_away_from_zero(total: int, mean: int) -> None:
    offsets = (total,) + (0,) * 15

    assert position_of(offsets)[0] == mean


def test_a_position_before_the_first_read_is_held_by_the_earliest_trial() -> None:
    offsets = (-40, -30, -30, -30) + (-20,) * 12

    mean, pcm = position_of(offsets)

    assert mean == -23
    assert pcm == disc(FIRST_READ_FRAME - 23, 8)[: len(pcm)]
    assert len(pcm) == 8 * SECTOR - 17 * FRAME


def test_trials_are_measured_as_far_as_the_search_reaches() -> None:
    offsets = (TRIAL_FRAMES, -TRIAL_FRAMES) + (0,) * 14

    assert position_of(offsets)[0] == 0


def test_a_trial_that_failed_or_was_not_found_counts_as_unshifted() -> None:
    far = disc(FIRST_READ_FRAME + TRIAL_FRAMES + 1, 8)
    trials = [None, far] + [disc(FIRST_READ_FRAME + 16, 8)] * 14

    position = start_position(disc(FIRST_READ_FRAME, 8), trials, PROBE)

    assert position.trial_offsets == (None, None) + (16,) * 14
    assert position.offset_frames == 14
