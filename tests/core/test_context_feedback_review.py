"""Independent checks for acquisition feedback from an unresolved audio tail."""

import random
from array import array
from dataclasses import replace

import pytest

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.devices import ReadBlock
from openaudiocopy.core.extraction.secure.agreement import ReadAgreement
from openaudiocopy.core.extraction.secure.fragments import UNKNOWN, WordRead
from openaudiocopy.core.extraction.secure.frame_sources import needs_following_context
from openaudiocopy.core.extraction.secure.positions import word_positions
from openaudiocopy.core.extraction.secure.reader import SecureReader
from openaudiocopy.core.extraction.secure.start_alignment import word_read
from openaudiocopy.core.extraction.secure.windows import ReadWindows
from openaudiocopy.core.models.disc import DiscLayout, DiscTrack
from openaudiocopy.core.models.recovery import RecoveryQuality, SecureSettings
from openaudiocopy.core.models.units import (
    SampleFramePosition,
    SampleRange,
    SectorAddress,
    SectorCount,
)
from openaudiocopy.devices.virtual import MemoryPcm, VirtualDrive

PCM = random.Random(30771).randbytes(2352)
WANTED = SampleRange(SampleFramePosition(5880), SampleFramePosition(6468))


def fixture(
    missing: int = 587,
) -> tuple[ReadAgreement, list[array[int]], tuple[WordRead, ...], list[ReadBlock]]:
    agreement = ReadAgreement.from_selection(
        PCM,
        (SampleRange(SampleFramePosition(missing), SampleFramePosition(missing + 1)),),
    )
    blocks = [
        ReadBlock(
            media_id="feedback-review",
            start=SectorAddress(10),
            pcm=PCM,
            fresh=True,
            acquisition_id=index + 1,
        )
        for index in range(16)
    ]
    origins = [word_positions(0, 1176) for _ in blocks]
    for origin in origins:
        origin[missing * 2 : missing * 2 + 2] = array("i", (UNKNOWN, UNKNOWN))
    reads = tuple(word_read(block, 0) for block in blocks)
    return agreement, origins, reads, blocks


def feedback(
    agreement: ReadAgreement,
    origins: list[array[int]],
    reads: tuple[WordRead, ...],
    blocks: list[ReadBlock],
    *,
    required: int = 6,
    cancel: CancellationToken | None = None,
) -> bool:
    return needs_following_context(
        agreement,
        origins,
        reads,
        0,
        WANTED,
        blocks,
        required,
        cancel or CancellationToken(),
    )


def test_tail_feedback_cannot_publish_the_unplaced_frame() -> None:
    agreement, origins, reads, blocks = fixture()
    original_origins = [row.tolist() for row in origins]
    assert feedback(agreement, origins, reads, blocks)
    assert agreement.pcm is None
    assert agreement.unresolved == (
        SampleRange(SampleFramePosition(587), SampleFramePosition(588)),
    )
    assert b"".join(portion.pcm for portion in agreement.confirmed) == PCM[:-4]
    assert [row.tolist() for row in origins] == original_origins


@pytest.mark.parametrize("support", (0, 5, 8, 9, 16))
def test_tail_feedback_retains_original_majority_and_minimum(support: int) -> None:
    agreement, origins, reads, blocks = fixture()
    changed = [
        block if index < support else replace(block, c2_masks=bytes(587) + b"\x0f")
        for index, block in enumerate(blocks)
    ]
    assert feedback(agreement, origins, reads, changed) == (support >= 9)
    assert feedback(agreement, origins, reads, changed, required=10) == (support >= 10)


def test_tail_feedback_does_not_combine_separate_stereo_channel_votes() -> None:
    agreement, origins, reads, blocks = fixture()
    changed = []
    for index, block in enumerate(blocks):
        frame = PCM[-4:]
        if index < 8:
            frame = frame[:2] + b"\x34\x12"
        else:
            frame = b"\x78\x56" + frame[2:]
        changed.append(replace(block, pcm=PCM[:-4] + frame))
    assert not feedback(agreement, origins, reads, changed)


@pytest.mark.parametrize("missing", (0, 300, 571, 572, 587))
def test_only_unplaced_tail_frames_request_following_audio(missing: int) -> None:
    agreement, origins, reads, blocks = fixture(missing)
    assert feedback(agreement, origins, reads, blocks) == (missing >= 572)
    placed = [word_positions(0, 1176) for _ in blocks]
    assert not feedback(agreement, placed, reads, blocks)


def test_missing_original_coverage_does_not_reduce_the_denominator() -> None:
    agreement, origins, reads, blocks = fixture()
    shorter = [
        block if index < 8 else replace(block, pcm=block.pcm[:-4])
        for index, block in enumerate(blocks)
    ]
    assert not feedback(agreement, origins, reads, shorter)


def test_existing_following_audio_does_not_request_more_context() -> None:
    agreement, origins, _, blocks = fixture()
    extended = [replace(block, pcm=block.pcm + bytes(2352)) for block in blocks]
    reads = tuple(word_read(block, 0) for block in extended)
    assert not feedback(agreement, origins, reads, extended)


def test_tail_feedback_honors_cancellation() -> None:
    values = fixture()
    cancel = CancellationToken()
    cancel.cancel()
    with pytest.raises(JobCancelled):
        feedback(*values, cancel=cancel)


@pytest.mark.parametrize(
    ("quality", "initial_bad_reads"),
    (
        (RecoveryQuality.LOW, 6),
        (RecoveryQuality.MEDIUM, 12),
        (RecoveryQuality.HIGH, 24),
    ),
)
def test_value_disagreement_keeps_the_ordinary_recovery_budget(
    monkeypatch: pytest.MonkeyPatch,
    quality: RecoveryQuality,
    initial_bad_reads: int,
) -> None:
    source = random.Random(78129).randbytes(30 * 2352)
    layout = DiscLayout(
        "context-budget-review",
        (DiscTrack(1, SectorAddress(0), SectorAddress(30)),),
        SectorAddress(30),
    )
    drive = VirtualDrive(layout, MemoryPcm(source))
    available = SampleRange(SampleFramePosition(0), SampleFramePosition(30 * 588))

    for supplemental in (False, True):
        with monkeypatch.context() as patch, drive.open(layout.media_id) as native:
            if not supplemental:
                patch.setattr(ReadWindows, "for_recovery", ReadWindows.for_block)

            class Session:
                def __init__(self) -> None:
                    self.layout = layout
                    self.requests: list[tuple[int, int]] = []

                def read(
                    self,
                    start: SectorAddress,
                    count: SectorCount,
                    cancel: CancellationToken,
                    *,
                    bypass_cache: bool = False,
                    c2: bool = False,
                ) -> ReadBlock:
                    self.requests.append((start, count))
                    block = native.read(
                        start, count, cancel, bypass_cache=bypass_cache, c2=c2
                    )
                    call = len(self.requests)
                    if call <= initial_bad_reads or count > 3:
                        return replace(
                            block,
                            pcm=random.Random(1000 + call).randbytes(len(block.pcm)),
                        )
                    return block

            session = Session()
            reader = SecureReader(
                session,
                drive.info,
                available,
                SecureSettings(quality=quality, align_reads=False),
            )
            result = reader.read(SectorAddress(10), SectorCount(1), CancellationToken())

        assert result.pcm == source[10 * 2352 : 11 * 2352]
        assert len(session.requests) == reader.report.attempts == quality.attempts
        assert reader.report.independent_reads == quality.attempts
        assert all(count == 3 for _, count in session.requests)
