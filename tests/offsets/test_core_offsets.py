"""The offset model every reader, writer and calibration uses."""

import pytest

from openaudiocopy.core.offsets import (
    OffsetCdMeaning,
    OffsetMode,
    burn_delay,
    combined_offset,
    corrections,
    offset_cd_measurement,
    read_offset_cd,
    write_offset,
)

DRIVES = [(6, -6), (30, 30), (-1164, 0), (667, -12)]


@pytest.mark.parametrize(("read", "write"), DRIVES)
def test_a_burn_cancels_where_the_writer_puts_the_audio(read: int, write: int) -> None:
    # A writer with write offset W puts sample s at s + W; the burn moves the
    # audio by the delay first, so with its own write offset s lands at s.
    sample = 1000
    assert sample + burn_delay(write) + write == sample


@pytest.mark.parametrize(("read", "write"), DRIVES)
def test_an_offset_cd_gives_the_combined_or_the_read_offset(
    read: int, write: int
) -> None:
    combined = combined_offset(read, write)
    # Burned with no write offset, the CD measures the combined offset, and
    # the read offset known gives the write offset back.
    assert offset_cd_measurement(read, write, 0) == combined
    assert write_offset(combined, read) == write
    # Burned with the writer's own write offset, it measures the read offset.
    assert offset_cd_measurement(read, write, write) == read


def test_combined_mode_reads_with_the_combined_offset_and_burns_without_one() -> None:
    assert corrections(OffsetMode.COMBINED, read=6, write=-6, combined=0) == (
        corrections(OffsetMode.READ, read=0, write=0, combined=99)
    )
    used = corrections(OffsetMode.READ, read=6, write=-6, combined=0)
    assert (used.read, used.write) == (6, -6)


def test_what_an_offset_cd_tells_depends_on_how_it_was_burned() -> None:
    # A drive with read offset +6, burned with no write offset, measured +0.
    own = read_offset_cd(0, burned_with=0, read=6)
    assert own.meaning == OffsetCdMeaning.COMBINED
    assert (own.combined, own.write, own.read) == (0, -6, None)

    burned = read_offset_cd(6, burned_with=-6, read=None)
    assert burned.meaning == OffsetCdMeaning.READ_OFFSET and burned.read == 6

    unknown = read_offset_cd(66, burned_with=None, read=48)
    assert unknown.meaning == OffsetCdMeaning.UNKNOWN
    assert (unknown.read, unknown.combined, unknown.write) == (None, None, None)
