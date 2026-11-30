"""Whole-turn displacement, checked against figures that do not come from the code.

The physical-disc figures were measured on a scratched 80-minute pressing whose
Track 19 begins at sector 326,075. Around sector 331,177 its drive returned
audio displaced by 12,924 to 13,050 frames, and once by 25,908.
"""

import pytest

from openaudiocopy.core.analysis.disc_turns import (
    SkippedTurns,
    skipped_turns,
    turn_frames,
    whole_turns,
)
from openaudiocopy.core.jobs.model import PassResult, PassStatus, TrackResult
from openaudiocopy.core.jobs.read_notices import skipped_turn_notices
from openaudiocopy.core.models.disc import DiscLayout, DiscTrack
from openaudiocopy.core.models.operation import ReadPass
from openaudiocopy.core.models.recovery import (
    DisplacedReads,
    RecoveryReport,
    RecoveryStatus,
)
from openaudiocopy.core.models.units import (
    SampleFramePosition,
    SampleRange,
    SectorAddress,
)

FRAMES = 588
SCRATCH_SECTOR = SectorAddress(331_177)
SCRATCH_BLOCK = SampleRange(
    SampleFramePosition(SCRATCH_SECTOR * FRAMES),
    SampleFramePosition((SCRATCH_SECTOR + 20) * FRAMES),
)


def report(*blocks: DisplacedReads) -> RecoveryReport:
    """Report blocks that were reread; neighbouring ones form one stretch."""
    stretches: list[SampleRange] = []
    for block in sorted(blocks, key=lambda item: item.source.start):
        if stretches and stretches[-1].end == block.source.start:
            stretches[-1] = SampleRange(stretches[-1].start, block.source.end)
        else:
            stretches.append(block.source)

    return RecoveryReport(
        status=RecoveryStatus.RECOVERED,
        reread_ranges=tuple(stretches),
        displaced_reads=blocks,
    )


@pytest.mark.parametrize(
    ("sector", "nominal_frames"),
    [
        # At 1.3 m/s and 1.6 µm, sector 0 lies at 25.03 mm: 0.1210 s a turn.
        (0, 5_334),
        # Sector 333,000, 74 minutes in, lies at 59.72 mm: 0.2886 s a turn.
        (333_000, 12_728),
    ],
)
def test_a_standard_disc_lies_between_the_shortest_and_longest_turn(
    sector: int, nominal_frames: int
) -> None:
    shortest, longest = turn_frames(SectorAddress(sector))

    assert shortest < nominal_frames < longest
    assert longest < 1.35 * shortest


def test_turns_grow_towards_the_edge_of_the_disc() -> None:
    inner = turn_frames(SectorAddress(0))
    outer = turn_frames(SectorAddress(300_000))

    assert outer[0] > 2 * inner[0]
    assert outer[1] > 2 * inner[1]


def test_the_first_pregap_lies_at_the_start_of_the_spiral() -> None:
    assert turn_frames(SectorAddress(-150)) == turn_frames(SectorAddress(-400))
    assert turn_frames(SectorAddress(-150))[0] < turn_frames(SectorAddress(0))[0]


@pytest.mark.parametrize(
    ("displacement", "turns"),
    [
        (12_924, 1),
        (12_954, 1),
        (13_050, 1),
        (-12_954, -1),
        (25_908, 2),
        (-25_908, -2),
    ],
)
def test_the_displacements_measured_on_a_scratched_disc_are_whole_turns(
    displacement: int, turns: int
) -> None:
    assert whole_turns(displacement, SCRATCH_SECTOR) == turns


@pytest.mark.parametrize("displacement", [0, 6, 150, -588, 4 * 588, 9_000, 20_000])
def test_other_displacements_at_that_position_fit_no_turn_count(
    displacement: int,
) -> None:
    assert whole_turns(displacement, SCRATCH_SECTOR) is None


def test_three_reads_that_agree_on_the_turn_are_reported() -> None:
    displaced = DisplacedReads(SCRATCH_BLOCK, (-12_924, -13_050, -25_908, 150))

    assert skipped_turns(report(displaced)) == (
        SkippedTurns(source=SCRATCH_BLOCK, reads=3, turns=(-1, -2)),
    )


def test_two_reads_from_a_turn_away_are_not_reported() -> None:
    displaced = DisplacedReads(SCRATCH_BLOCK, (-12_954, -12_954, 150, 150, 150))

    assert not skipped_turns(report(displaced))


def test_possible_turn_lengths_that_disagree_are_not_reported() -> None:
    # Each could be one turn of some disc, but not of the same disc.
    displaced = DisplacedReads(SCRATCH_BLOCK, (-11_600, -12_954, -14_300))

    assert not skipped_turns(report(displaced))


def block_after(source: SampleRange, gap_blocks: int = 0) -> SampleRange:
    start = source.end + gap_blocks * 20 * FRAMES
    return SampleRange(
        SampleFramePosition(start), SampleFramePosition(start + 20 * FRAMES)
    )


def test_reads_of_neighbouring_reread_blocks_are_counted_together() -> None:
    # A defect displaces a read or two in each block it touches.
    second = block_after(SCRATCH_BLOCK)
    third = block_after(second)
    blocks = (
        DisplacedReads(SCRATCH_BLOCK, (-12_954,)),
        DisplacedReads(second, (-12_954,)),
        DisplacedReads(third, (-12_960, 150)),
    )

    assert skipped_turns(report(*blocks)) == (
        SkippedTurns(
            source=SampleRange(SCRATCH_BLOCK.start, third.end), reads=3, turns=(-1,)
        ),
    )


def test_reads_of_separate_stretches_are_not_counted_together() -> None:
    # Single displaced reads in places that otherwise read are what a seek
    # that settled wrongly leaves behind.
    second = block_after(SCRATCH_BLOCK, gap_blocks=5)
    third = block_after(second, gap_blocks=5)
    blocks = (
        DisplacedReads(SCRATCH_BLOCK, (-12_954,)),
        DisplacedReads(second, (-12_954,)),
        DisplacedReads(third, (-12_954,)),
    )

    assert not skipped_turns(report(*blocks))


def test_a_displaced_block_outside_any_reread_stretch_is_ignored() -> None:
    stray = RecoveryReport(
        status=RecoveryStatus.RECOVERED,
        displaced_reads=(DisplacedReads(SCRATCH_BLOCK, (-12_954,) * 3),),
    )

    assert not skipped_turns(stray)


LAYOUT = DiscLayout(
    "skipped-turn-notices",
    (
        DiscTrack(1, SectorAddress(0), SectorAddress(326_075)),
        DiscTrack(2, SectorAddress(326_075), SectorAddress(343_205)),
    ),
    SectorAddress(343_205),
)


def track(number: int, *reports: RecoveryReport) -> TrackResult:
    kinds = (ReadPass.TEST, ReadPass.COPY)
    return TrackResult(
        number=number,
        title="",
        passes=tuple(
            PassResult(kind=kind, status=PassStatus.COMPLETE, recovery=recovery)
            for kind, recovery in zip(kinds, reports, strict=False)
        ),
    )


def test_a_track_with_skipped_turns_gets_one_notice_at_its_own_time() -> None:
    skipped = report(DisplacedReads(SCRATCH_BLOCK, (-12_924, -12_954, -13_050)))
    tracks = (track(1, report()), track(2, skipped, skipped))

    notices = skipped_turn_notices(tracks, LAYOUT)

    # The block begins 5,102 sectors, 68 seconds, into the second track.
    assert len(notices) == 1
    assert notices[0].startswith(
        "Track 02: 6 reads at 0:01:08 returned audio from one turn of the disc away."
    )
    assert "scratch or dirt" in notices[0]


def test_a_notice_covers_every_affected_block_and_the_farthest_skip() -> None:
    later = SampleRange(
        SampleFramePosition(SCRATCH_BLOCK.start + 3 * 44_100),
        SampleFramePosition(SCRATCH_BLOCK.end + 3 * 44_100),
    )
    skipped = report(
        DisplacedReads(SCRATCH_BLOCK, (-12_954, -12_954, -12_954)),
        DisplacedReads(later, (-25_908, -25_908, -25_908, -12_954)),
    )

    notices = skipped_turn_notices((track(2, skipped),), LAYOUT)

    assert notices[0].startswith(
        "Track 02: 7 reads between 0:01:08 and 0:01:11 returned audio from up to two "
        "turns of the disc away."
    )


def test_displaced_reads_that_fit_no_turn_give_no_notice() -> None:
    jitter = report(DisplacedReads(SCRATCH_BLOCK, (150, 150, 150, -90)))

    assert not skipped_turn_notices((track(2, jitter),), LAYOUT)
