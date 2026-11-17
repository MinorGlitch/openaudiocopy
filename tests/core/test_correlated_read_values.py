"""Read agreement cannot distinguish a repeatable error from recorded audio."""

import json
import random
from array import array
from dataclasses import replace

import pytest
from core.test_secure_reader import AVAILABLE, LOW, PCM, drive

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.extraction.secure.agreement import compare_reads
from openaudiocopy.core.extraction.secure.alignment import Candidate
from openaudiocopy.core.extraction.secure.fragments import WordRead
from openaudiocopy.core.extraction.secure.frame_sources import select_frames
from openaudiocopy.core.extraction.secure.reader import SecureReader
from openaudiocopy.core.models.recovery import RecoveryReport, RecoveryStatus
from openaudiocopy.core.models.units import (
    SampleFramePosition,
    SampleRange,
    SectorAddress,
    SectorCount,
)
from openaudiocopy.devices.virtual import FaultKind, ReadFault
from openaudiocopy.persistence.records import RecordCodec


@pytest.mark.parametrize("support,other", [(9, 7), (37, 27), (67, 61), (127, 1)])
@pytest.mark.parametrize("position", [0, 255, 256, 587])
def test_majority_remains_observed_audio_but_records_the_competing_value(
    support: int, other: int, position: int
) -> None:
    pcm = random.Random(72).randbytes(588 * 4)
    changed = bytearray(pcm)
    changed[position * 4] ^= 0x55
    candidates = [Candidate(bytes(changed))] * support + [Candidate(pcm)] * other

    result = compare_reads(candidates, 588, 6, CancellationToken())

    assert result.pcm == changed
    assert result.pcm != pcm
    assert result.conflicting_ranges == (
        SampleRange(SampleFramePosition(position), SampleFramePosition(position + 1)),
    )
    assert not result.unresolved

    # Changing the reference's identity does not change anything observable in
    # these reads. The same decision can be right or wrong; a vote cannot tell.
    candidates = [Candidate(pcm)] * support + [Candidate(bytes(changed))] * other
    mirrored = compare_reads(candidates, 588, 6, CancellationToken())
    assert mirrored.pcm == pcm
    assert mirrored.conflicting_ranges


@pytest.mark.parametrize("c2", [False, True])
def test_reconstructed_frames_report_only_clean_placed_conflicts(c2: bool) -> None:
    pcm = random.Random(73).randbytes(588 * 4)
    changed = bytearray(pcm)
    changed[256 * 4] ^= 0x55
    flags = bytearray(588 * 2)
    if c2:
        flags[256 * 2] = 1
    reads = tuple(
        WordRead(i + 1, 0, 0, bytes(changed) if i < 9 else pcm, bytes(flags))
        for i in range(16)
    )
    # Only the minority is C2-marked in this case. Marked values are not clean
    # evidence for either candidate and must not produce a conflict warning.
    reads = tuple(
        replace(read, flags=bytes(1176)) if index < 9 else read
        for index, read in enumerate(reads)
    )
    origins = [array("i", range(1176)) for _ in reads]
    result, sources = select_frames(
        1176,
        origins,
        reads,
        0,
        SampleRange(SampleFramePosition(0), SampleFramePosition(588)),
        6,
        CancellationToken(),
    )

    assert result.pcm == changed
    assert bool(result.conflicting_ranges) is not c2
    assert sources


def test_unanimous_wrong_reads_have_no_observable_conflict() -> None:
    pcm = bytes.fromhex("01020304") * 588
    result = compare_reads([Candidate(pcm)] * 3, 588, 3, CancellationToken())

    assert result.pcm == pcm
    assert not result.conflicting_ranges


def test_adjacent_conflicts_join_across_vote_chunks() -> None:
    pcm = random.Random(39).randbytes(588 * 4)
    changed = bytearray(pcm)
    for frame in range(254, 258):
        changed[frame * 4] ^= 1
    result = compare_reads(
        [Candidate(pcm)] * 9 + [Candidate(bytes(changed))] * 7,
        588,
        6,
        CancellationToken(),
    )
    assert result.pcm == pcm
    assert result.conflicting_ranges == (
        SampleRange(SampleFramePosition(254), SampleFramePosition(258)),
    )


@pytest.mark.parametrize("wrong_majority", [False, True])
def test_reader_and_saved_reports_retain_conflicts_for_either_majority(
    wrong_majority: bool,
) -> None:
    faults = tuple(
        ReadFault(
            attempt,
            FaultKind.CORRUPT,
            corrupt_frames=(7,),
            disc_relative=True,
        )
        for attempt in range(1, 17)
        if (attempt % 3 != 2) == wrong_majority
    )
    source = drive(faults)
    with source.open(source.layout.media_id) as session:
        reader = SecureReader(session, source.info, AVAILABLE, LOW)
        result = reader.read(SectorAddress(0), SectorCount(1), CancellationToken())

    assert (result.pcm != PCM[:2352]) == wrong_majority
    assert reader.report.status == RecoveryStatus.RECOVERED
    assert reader.report.conflicting_read_ranges == (
        SampleRange(SampleFramePosition(7), SampleFramePosition(8)),
    )
    codec = RecordCodec(RecoveryReport)
    assert codec.decode(codec.encode(reader.report), RecoveryReport) == reader.report


def test_c2_exclusion_does_not_report_a_clean_conflict() -> None:
    pcm, changed = b"\x01\x02\x03\x04", b"\x01\x02\x03\x05"
    reads = [Candidate(pcm)] * 9 + [Candidate(changed, b"\x01")] * 7

    result = compare_reads(reads, 1, 6, CancellationToken())

    assert result.pcm == pcm
    assert not result.conflicting_ranges


@pytest.mark.parametrize("missing", ["conflicting_read_ranges", "status", "attempts"])
def test_saved_report_requires_all_current_fields(missing: str) -> None:
    codec = RecordCodec(RecoveryReport)
    document = json.loads(codec.encode(RecoveryReport()))
    del document["fields"][missing]

    with pytest.raises(ValueError, match="Invalid saved record"):
        codec.decode(json.dumps(document), RecoveryReport)


def test_saved_report_rejects_obsolete_fields() -> None:
    codec = RecordCodec(RecoveryReport)
    document = json.loads(codec.encode(RecoveryReport()))
    document["fields"]["obsolete_recovery_policy"] = False
    with pytest.raises(ValueError, match="Invalid saved record"):
        codec.decode(json.dumps(document), RecoveryReport)
