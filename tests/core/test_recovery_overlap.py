"""Accurate-stream recovery can use accepted overlap without requiring it."""

import random
from dataclasses import replace

import pytest

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.devices import ReadBlock
from openaudiocopy.core.extraction.secure.alignment import Anchor, Candidate, align_read
from openaudiocopy.core.extraction.secure.checks import check_recovery
from openaudiocopy.core.extraction.secure.reader import SecureReader
from openaudiocopy.core.models.disc import DiscLayout, DiscTrack
from openaudiocopy.core.models.recovery import RecoveryQuality, SecureSettings
from openaudiocopy.core.models.units import (
    SampleFramePosition,
    SampleRange,
    SectorAddress,
    SectorCount,
)
from openaudiocopy.devices.virtual import FaultKind, MemoryPcm, ReadFault, VirtualDrive

PCM = random.Random(71931).randbytes(8 * 2352)
WANTED = SampleRange(SampleFramePosition(2 * 588), SampleFramePosition(3 * 588))
ANCHOR = Anchor(SampleFramePosition(588), PCM[2352:4704])


def _reads() -> tuple[list[ReadBlock], list[Candidate]]:
    blocks = []
    candidates = []
    for index in range(16):
        start = 2 - index % 3
        data = bytearray(PCM[start * 2352 : (start + 3) * 2352])
        # Eight starts disagree, so the nominal prefix has no strict majority.
        # Ten packets include preceding audio. At most one of those ten has
        # damage at any requested frame; no anchor bytes count as votes.
        if index % 3 == 0 or index in (1, 2):
            data[(2 - start) * 2352 + index % 4 * 4] ^= index + 1
        block = ReadBlock(
            "recovery-overlap",
            SectorAddress(start),
            bytes(data),
            acquisition_id=index + 1,
            fresh=True,
        )
        blocks.append(block)
        candidate = align_read(block, WANTED, None, 588, CancellationToken())
        assert candidate is not None
        candidates.append(candidate)
    return blocks, candidates


@pytest.mark.parametrize("reverse", [False, True])
def test_previous_audio_locates_damaged_starts_without_adding_votes(
    reverse: bool,
) -> None:
    blocks, candidates = _reads()
    if reverse:
        blocks.reverse()
        candidates.reverse()
    token = CancellationToken()
    baseline = check_recovery(
        blocks, candidates, WANTED, None, token, align_reads=False
    )
    assert baseline.agreement.pcm is None

    result = check_recovery(
        blocks, candidates, WANTED, ANCHOR, token, align_reads=False
    )

    assert result.agreement.pcm == PCM[4704:7056]
    assert result.agreement.pcm is not None
    by_id = {block.acquisition_id: block for block in blocks}
    for span in result.sources:
        ids = {source.acquisition_id for source in span.observations}
        assert len(ids) > len(blocks) // 2
        expected = result.agreement.pcm[span.source.start * 4 : span.source.end * 4]
        for source in span.observations:
            start = source.word_offset * 2
            assert (
                by_id[source.acquisition_id].pcm[start : start + len(expected)]
                == expected
            )


def test_unplaced_reads_still_prevent_a_minority_from_winning() -> None:
    blocks, candidates = _reads()
    blocks.extend(
        replace(
            blocks[0],
            pcm=bytes([index]) * len(blocks[0].pcm),
            acquisition_id=17 + index,
        )
        for index in range(7)
    )
    result = check_recovery(
        blocks, candidates, WANTED, ANCHOR, CancellationToken(), align_reads=False
    )
    assert result.agreement.pcm is None


def test_c2_flags_cannot_be_overruled_by_previous_accepted_audio() -> None:
    blocks, candidates = _reads()
    for index, block in enumerate(blocks):
        if index >= 8:
            flags = bytearray(len(block.pcm) // 4)
            flags[2 * 588 - block.start * 588] = 0xF
            blocks[index] = replace(block, c2_masks=bytes(flags))
    result = check_recovery(
        blocks, candidates, WANTED, ANCHOR, CancellationToken(), align_reads=False
    )
    assert result.agreement.pcm is None
    assert any(part.start == 0 for part in result.agreement.unresolved)


def test_unusable_overlap_does_not_discard_nominal_recovery() -> None:
    blocks, candidates = _reads()
    blocks = [
        replace(block, pcm=PCM[block.start * 2352 : (block.start + 3) * 2352])
        for block in blocks
    ]
    candidates = [Candidate(PCM[4704:7056])] * len(blocks)
    wrong_anchor = replace(ANCHOR, pcm=bytes(len(ANCHOR.pcm)))
    result = check_recovery(
        blocks, candidates, WANTED, wrong_anchor, CancellationToken(), align_reads=False
    )
    assert result.agreement.pcm == PCM[4704:7056]

    # Drives requiring alignment retain the mandatory previous-audio check.
    required = check_recovery(
        blocks, candidates, WANTED, wrong_anchor, CancellationToken()
    )
    assert required.agreement.pcm is None


def test_cancelled_overlap_recovery_cannot_publish() -> None:
    blocks, candidates = _reads()
    token = CancellationToken()
    token.cancel()
    with pytest.raises(JobCancelled):
        check_recovery(blocks, candidates, WANTED, ANCHOR, token, align_reads=False)


def test_accurate_stream_reader_retains_previous_audio_for_recovery() -> None:
    layout = DiscLayout(
        "recovery-overlap",
        (DiscTrack(1, SectorAddress(0), SectorAddress(8)),),
        SectorAddress(8),
    )
    faults = tuple(
        ReadFault(
            call=4 + index,
            kind=FaultKind.CORRUPT,
            corrupt_frames=(2 * 588 + index % 4,),
            disc_relative=True,
        )
        for index in range(16)
        if index % 3 == 0 or index in (1, 2)
    )
    drive = VirtualDrive(layout, MemoryPcm(PCM), faults=faults)
    available = SampleRange(SampleFramePosition(0), SampleFramePosition(8 * 588))
    with drive.open(layout.media_id) as session:
        reader = SecureReader(
            session,
            drive.info,
            available,
            SecureSettings(quality=RecoveryQuality.LOW, align_reads=False),
        )
        preceding = reader.read(SectorAddress(1), SectorCount(1), CancellationToken())
        result = reader.read(SectorAddress(2), SectorCount(1), CancellationToken())

    assert preceding.pcm == ANCHOR.pcm
    assert result.pcm == PCM[4704:7056]
    assert reader.report.attempts == 18
