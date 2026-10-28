"""Constant-audio recovery must preserve all-observation majority thresholds."""

import struct
from dataclasses import replace

import pytest
from core.test_gap_silence import gap_drive

from openaudiocopy.application.gaps import analyze_drive_gaps
from openaudiocopy.core.analysis.gaps import GapStatus
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import ReadBlock
from openaudiocopy.core.extraction.secure.reconstruction import reconstruct
from openaudiocopy.core.models.recovery import RecoveryQuality, SecureSettings
from openaudiocopy.core.models.units import (
    SampleFramePosition,
    SampleRange,
    SectorAddress,
)
from openaudiocopy.devices.virtual import FaultKind, ReadFault

WANTED = SampleRange(SampleFramePosition(3 * 588), SampleFramePosition(4 * 588))


def observations(
    clean: int, *, word: int = 0, right: int | None = None
) -> list[ReadBlock]:
    frame = struct.pack("<hh", word, word if right is None else right)
    blocks = []
    for index in range(16):
        start = index % 3
        pcm = bytearray(frame * (5 * 588))
        if index >= clean:
            # Distinct nonconstant observations remain unknown placement evidence.
            struct.pack_into("<h", pcm, (3 - start) * 2352 + 200, index + 17)
        blocks.append(
            ReadBlock(
                media_id="constant-gap",
                start=SectorAddress(start),
                pcm=bytes(pcm),
                acquisition_id=index + 1,
                fresh=True,
                c2_errors=bytes(5 * 588),
            )
        )
    return blocks


@pytest.mark.parametrize("word", [0, -32768, 173])
@pytest.mark.parametrize("order", ["good-first", "bad-first", "reverse"])
def test_constant_majority_uses_whole_observed_windows_independently_of_order(
    word: int, order: str
) -> None:
    blocks = observations(9, word=word)
    if order == "bad-first":
        blocks = blocks[9:] + blocks[:9]
    elif order == "reverse":
        blocks.reverse()
    result = reconstruct(blocks, WANTED, None, 6, CancellationToken())
    assert result.consensus.pcm == struct.pack("<hh", word, word) * WANTED.frames
    assert not result.consensus.unresolved


@pytest.mark.parametrize("clean", [5, 6, 8])
def test_unknown_nonconstant_observations_cannot_make_a_constant_minority_win(
    clean: int,
) -> None:
    result = reconstruct(observations(clean), WANTED, None, 6, CancellationToken())
    assert result.consensus.pcm is None
    assert result.consensus.unresolved


def test_constant_proof_still_requires_explicit_minimum_count() -> None:
    blocks = observations(4)[:5]
    result = reconstruct(blocks, WANTED, None, 6, CancellationToken())
    assert result.consensus.pcm is None


@pytest.mark.parametrize("guard", ["before", "after"])
def test_c2_warning_in_placement_guard_does_not_count_as_clean_support(
    guard: str,
) -> None:
    blocks = observations(9)
    block = blocks[0]
    flags = bytearray(block.c2_errors or b"")
    position = WANTED.start - 1 if guard == "before" else WANTED.end
    flags[position - block.start * 588] = 1
    blocks[0] = replace(block, c2_errors=bytes(flags))
    result = reconstruct(blocks, WANTED, None, 6, CancellationToken())
    assert result.consensus.pcm is None


@pytest.mark.parametrize("guard", ["before", "after"])
def test_nonconstant_placement_guard_is_unknown_even_with_constant_requested_audio(
    guard: str,
) -> None:
    blocks = observations(9)
    block = blocks[0]
    data = bytearray(block.pcm)
    position = WANTED.start - 1 if guard == "before" else WANTED.end
    struct.pack_into("<h", data, (position - block.start * 588) * 4, 1)
    blocks[0] = replace(block, pcm=bytes(data))
    result = reconstruct(blocks, WANTED, None, 6, CancellationToken())
    assert result.consensus.pcm is None


def test_stereo_channels_do_not_establish_ambiguous_word_phase() -> None:
    result = reconstruct(
        observations(9, word=123, right=-123), WANTED, None, 6, CancellationToken()
    )
    assert result.consensus.pcm is None


@pytest.mark.parametrize("c2", [False, True])
def test_one_corrupted_initial_gap_read_recovers_from_fifteen_clean_reads(
    c2: bool,
) -> None:
    drive = gap_drive(
        faults=(
            ReadFault(
                call=1,
                kind=FaultKind.CORRUPT,
                corrupt_frames=(50,),
                c2_frames=(50,) if c2 else (),
            ),
        ),
    )
    result = analyze_drive_gaps(
        drive,
        CancellationToken(),
        secure=SecureSettings(
            quality=RecoveryQuality.LOW,
            align_reads=False,
            bypass_cache=False,
            use_c2=c2,
        ),
    )
    first = result.gaps[0]
    assert first.status == GapStatus.SILENT
    assert first.measurement is not None and first.measurement.complete
    assert first.measurement.silence_percent == 100
    assert first.measurement.peak == 0
