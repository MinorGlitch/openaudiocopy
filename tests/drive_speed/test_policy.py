"""The recovery speed policy, driven by scripted observations without a device."""

from dataclasses import replace

import pytest
from support.drive_speed import clean, damaged, reread

from openaudiocopy.core.extraction.speed_policy import (
    CEILING_FAILURES,
    CLEAN_BACKOFF_SECTORS,
    INITIAL_CLEAN_SECTORS,
    RecoverySpeedPolicy,
)
from openaudiocopy.core.models.drive_speed import (
    ProgressEffect,
    SpeedEvaluation,
    SpeedReason,
    SpeedRequest,
)
from openaudiocopy.core.models.recovery import ReadObservation
from openaudiocopy.core.models.units import FRAMES_PER_SECTOR

# Halving from 4224 selects 1408, then 704, then 176.
RATES = (176, 704, 1408, 2816, 3520, 4224)
FIRST_INTERVAL = INITIAL_CLEAN_SECTORS * FRAMES_PER_SECTOR
BACKOFF = CLEAN_BACKOFF_SECTORS * FRAMES_PER_SECTOR


def apply(policy: RecoverySpeedPolicy, value: ReadObservation) -> SpeedRequest | None:
    """Observe a read and confirm any requested rate, as drive control does."""
    request = policy.observe(value)
    if request is not None:
        assert policy.applied(request, request.expected_kbps)
    return request


def slowed() -> RecoverySpeedPolicy:
    """Sectors 0-19 were confirmed by one round at 1408."""
    policy = RecoverySpeedPolicy(4224, RATES)
    apply(policy, damaged(0))
    apply(policy, reread(0, round_number=1, open_frames=0))

    assert policy.current == 1408
    return policy


def return_to_the_ceiling(policy: RecoverySpeedPolicy, first: int) -> int:
    """Read clean audio from this sector until the rate stops rising."""
    while policy.current < policy.ceiling:
        length = policy.clean_required // FRAMES_PER_SECTOR
        assert apply(policy, clean(first, length)) is not None
        first += length

    return first


def trouble_at_the_ceiling(policy: RecoverySpeedPolicy, blocks: int) -> int:
    """Follow each troubled block with the clean audio that restores the ceiling."""
    first = 0
    for _ in range(blocks):
        assert policy.current == policy.ceiling
        apply(policy, damaged(first, 1))
        apply(policy, reread(first, 1, round_number=1, open_frames=0))
        first = return_to_the_ceiling(policy, first + 1)

    return first


def test_clean_blocks_at_the_selected_rate_request_nothing() -> None:
    policy = RecoverySpeedPolicy(4224, RATES)

    for first in range(0, 400, 20):
        assert policy.observe(clean(first)) is None
    policy.finish()

    assert policy.current == policy.ceiling == 4224
    assert policy.evaluations == []


@pytest.mark.parametrize(
    ("current", "rates", "reduced"),
    [
        # 3520 and 2816 are more than half of 4224.
        (4224, RATES, 1408),
        # Exactly half is low enough.
        (1408, RATES, 704),
        # No choice is at most half, so the lowest one is taken.
        (4224, (2500, 3000, 3520, 4224), 2500),
    ],
)
def test_a_block_about_to_be_reread_gets_at_most_half_the_rate(
    current: int, rates: tuple[int, ...], reduced: int
) -> None:
    policy = RecoverySpeedPolicy(current, rates)
    value = damaged(0)

    request = policy.observe(value)

    assert request is not None
    assert request.reason == SpeedReason.RECOVERY
    assert request.requested_kbps == request.expected_kbps == reduced
    assert request.ceiling_kbps == current
    assert request.observation == value
    assert policy.applied(request, reduced)
    assert policy.current == reduced


def test_the_first_round_must_confirm_the_whole_block_to_keep_the_rate() -> None:
    policy = RecoverySpeedPolicy(4224, RATES)
    apply(policy, damaged(0))

    # The ordinary reads left every frame open, so 40 open frames after the
    # first round do not show that 1408 helped.
    request = apply(policy, reread(0, round_number=1, open_frames=40))

    assert request is not None and request.reason == SpeedReason.RECOVERY
    assert request.requested_kbps == 704
    assert policy.evaluations[-1].reported_kbps == 1408
    assert policy.evaluations[-1].effect == ProgressEffect.UNCHANGED


def test_later_rounds_hold_the_rate_while_they_settle_more_frames() -> None:
    policy = RecoverySpeedPolicy(4224, RATES)
    before = reread(0, round_number=1, open_frames=40)
    after = reread(0, round_number=4, open_frames=0)
    apply(policy, damaged(0))
    apply(policy, before)
    assert policy.current == 704

    assert policy.observe(reread(0, round_number=2, open_frames=12)) is None
    assert policy.observe(reread(0, round_number=3, open_frames=3)) is None
    assert policy.observe(after) is None

    assert policy.current == 704
    assert policy.evaluations[-1] == SpeedEvaluation(
        requested_kbps=704,
        reported_kbps=704,
        reason=SpeedReason.RECOVERY,
        before=before,
        after=after,
        effect=ProgressEffect.IMPROVED,
    )


def test_a_round_that_settles_no_more_frames_halves_the_rate_again() -> None:
    policy = RecoverySpeedPolicy(4224, RATES)
    apply(policy, damaged(0))
    apply(policy, reread(0, round_number=1, open_frames=40))
    assert policy.current == 704

    request = apply(policy, reread(0, round_number=2, open_frames=40))

    # A quarter of 704 is the highest choice at most half of it.
    assert request is not None and request.requested_kbps == 176
    assert policy.evaluations[-1].reported_kbps == 704
    assert policy.evaluations[-1].effect == ProgressEffect.UNCHANGED


def test_progress_is_measured_against_the_fewest_open_frames_of_a_trial() -> None:
    policy = RecoverySpeedPolicy(4224, RATES)
    apply(policy, damaged(0))
    apply(policy, reread(0, round_number=1, open_frames=40))
    assert policy.current == 704

    # Twelve open frames improve on forty, then only repeat this trial's best.
    assert policy.observe(reread(0, round_number=2, open_frames=12)) is None
    request = apply(policy, reread(0, round_number=3, open_frames=12))

    assert request is not None and request.requested_kbps == 176
    assert policy.evaluations[-1].reported_kbps == 704
    assert policy.evaluations[-1].effect == ProgressEffect.IMPROVED


def test_no_reduction_follows_at_the_lowest_confirmed_rate() -> None:
    policy = RecoverySpeedPolicy(4224, (1408, 4224))
    apply(policy, damaged(0))
    assert policy.current == 1408

    for round_number in range(1, 6):
        value = reread(0, round_number=round_number, open_frames=40)
        assert policy.observe(value) is None

    assert policy.current == 1408
    assert policy.evaluations[-1].effect == ProgressEffect.UNCHANGED


@pytest.mark.parametrize(
    ("open_after_rounds", "effect"),
    [
        ((), ProgressEffect.INSUFFICIENT),
        ((0,), ProgressEffect.IMPROVED),
        # Without a round before the reduction, open frames show no progress.
        ((7,), ProgressEffect.UNCHANGED),
        ((7, 7), ProgressEffect.UNCHANGED),
        # From the second round on, the first one is the comparison.
        ((7, 3), ProgressEffect.IMPROVED),
    ],
)
def test_a_reduction_is_evaluated_by_the_rounds_read_after_it(
    open_after_rounds: tuple[int, ...], effect: ProgressEffect
) -> None:
    # With a single lower rate, stalled rounds cannot start another trial.
    policy = RecoverySpeedPolicy(4224, (1408, 4224))
    before = damaged(0)
    apply(policy, before)

    after = before
    for round_number, open_frames in enumerate(open_after_rounds, start=1):
        after = reread(0, round_number=round_number, open_frames=open_frames)
        assert policy.observe(after) is None
    policy.finish()

    assert policy.evaluations == [
        SpeedEvaluation(
            requested_kbps=1408,
            reported_kbps=1408,
            reason=SpeedReason.RECOVERY,
            before=before,
            after=after,
            effect=effect,
        )
    ]


@pytest.mark.parametrize("rates", [(), (4224,), (4224, 8448)])
def test_without_a_lower_confirmed_rate_the_policy_is_off(
    rates: tuple[int, ...],
) -> None:
    policy = RecoverySpeedPolicy(4224, rates)

    assert not policy.enabled
    assert policy.observe(damaged(0)) is None


def test_repeated_trouble_at_the_ceiling_lowers_it_one_level() -> None:
    policy = RecoverySpeedPolicy(4224, RATES)
    first = trouble_at_the_ceiling(policy, CEILING_FAILURES - 1)
    assert policy.current == policy.ceiling == 4224
    assert policy.ceiling_failures == CEILING_FAILURES - 1

    request = apply(policy, damaged(first, 1))
    apply(policy, reread(first, 1, round_number=1, open_frames=0))

    # The ceiling moves to the next confirmed rate; the block is still read at
    # half the rate it failed at.
    assert request is not None
    assert request.requested_kbps == 1408
    assert request.ceiling_kbps == 3520
    assert policy.ceiling == 3520
    assert policy.ceiling_failures == 0
    # The clean interval starts over, lengthened once by this block's reduction.
    assert policy.clean_interval == FIRST_INTERVAL + BACKOFF

    first = return_to_the_ceiling(policy, first + 1)
    assert apply(policy, clean(first, 10_000)) is None
    assert policy.current == 3520


def test_trouble_below_the_ceiling_does_not_count_against_it() -> None:
    policy = RecoverySpeedPolicy(4224, RATES)

    for first in range(2 * CEILING_FAILURES):
        apply(policy, damaged(first, 1))
        apply(policy, reread(first, 1, round_number=1, open_frames=0))

    # Only the first block was read at the ceiling. Each later one found the
    # rate already reduced, and halved it again while a lower rate remained.
    assert policy.ceiling == 4224
    assert policy.ceiling_failures == 1
    assert policy.current == 176


def test_sustained_clean_audio_accelerates_one_step_at_a_time() -> None:
    policy = slowed()

    # The troubled block earns nothing; 100 clean sectors must follow it.
    assert apply(policy, clean(20, 99)) is None
    request = apply(policy, clean(119, 1))
    assert request is not None
    assert request.reason == SpeedReason.ACCELERATION
    assert request.requested_kbps == request.expected_kbps == 2816

    # That block's reduction lengthened the following intervals by 70 sectors.
    assert apply(policy, clean(120, 169)) is None
    request = apply(policy, clean(289, 1))
    assert request is not None and request.requested_kbps == 3520

    request = apply(policy, clean(290, 170))
    assert request is not None and request.requested_kbps == 4224
    assert apply(policy, clean(460, 10_000)) is None
    assert policy.current == 4224


def test_only_contiguous_clean_audio_counts_towards_acceleration() -> None:
    policy = slowed()
    assert apply(policy, clean(20, 60)) is None

    # A second pass over the same audio and a seek elsewhere both start again.
    assert apply(policy, clean(20, 60)) is None
    assert apply(policy, clean(300, 60)) is None

    assert apply(policy, clean(360, 39)) is None
    assert apply(policy, clean(399, 1)) is not None
    assert policy.current == 2816


def test_trouble_restarts_the_clean_count_even_at_the_lowest_rate() -> None:
    policy = RecoverySpeedPolicy(4224, (704, 4224))
    apply(policy, damaged(0))
    apply(policy, reread(0, round_number=1, open_frames=0))
    assert policy.current == 704
    assert apply(policy, clean(20, 99)) is None

    # No lower rate exists, so this block changes neither rate nor interval.
    assert policy.observe(damaged(119, 1)) is None
    assert policy.observe(reread(119, 1, round_number=1, open_frames=0)) is None
    assert policy.clean_interval == FIRST_INTERVAL + BACKOFF

    # The interrupted first interval is followed by the lengthened one.
    assert apply(policy, clean(120, 169)) is None
    request = apply(policy, clean(289, 1))
    assert request is not None and request.requested_kbps == 4224


def test_each_troubled_block_lengthens_the_clean_interval_once() -> None:
    policy = RecoverySpeedPolicy(4224, RATES)
    assert policy.clean_interval == FIRST_INTERVAL

    # Two reductions in one block.
    apply(policy, damaged(0))
    apply(policy, reread(0, round_number=1, open_frames=40))
    apply(policy, reread(0, round_number=2, open_frames=0))
    assert policy.current == 704
    assert policy.clean_interval == FIRST_INTERVAL + BACKOFF

    # Another troubled block, reduced to the lowest rate.
    apply(policy, damaged(20))
    apply(policy, reread(20, round_number=1, open_frames=0))
    assert policy.current == 176
    assert policy.clean_interval == FIRST_INTERVAL + 2 * BACKOFF

    # Trouble without a reduction.
    apply(policy, damaged(40))
    apply(policy, reread(40, round_number=1, open_frames=0))
    assert policy.clean_interval == FIRST_INTERVAL + 2 * BACKOFF


def test_sectors_of_a_block_share_its_one_addition_to_the_clean_interval() -> None:
    policy = RecoverySpeedPolicy(4224, RATES)

    # The block's read fails, and one of its sectors fails again on its own.
    apply(policy, damaged(0))
    assert policy.current == 1408
    assert policy.clean_interval == FIRST_INTERVAL + BACKOFF
    apply(policy, damaged(4, count=1))
    assert policy.current == 704
    apply(policy, reread(4, count=1, round_number=1, open_frames=0))
    # As in EAC, one failed block lengthens the interval once.
    assert policy.clean_interval == FIRST_INTERVAL + BACKOFF

    # The block is then reported as a whole, and the next one counts anew.
    apply(policy, reread(0, round_number=1, open_frames=0))
    apply(policy, damaged(20))
    assert policy.current == 176
    assert policy.clean_interval == FIRST_INTERVAL + 2 * BACKOFF


def test_a_later_pass_over_a_troubled_block_is_a_troubled_block_again() -> None:
    policy = RecoverySpeedPolicy(4224, RATES)

    # Test, then Copy, of a track that fits in one block.
    for _ in range(2):
        apply(policy, damaged(0))
        apply(policy, reread(0, round_number=1, open_frames=0))

    assert policy.current == 704
    assert policy.clean_interval == FIRST_INTERVAL + 2 * BACKOFF


def test_clean_audio_returns_to_the_selected_automatic_mode() -> None:
    # The automatic rate was only observed; 4234 is not a numeric choice.
    policy = RecoverySpeedPolicy(4234, (1765, 2823), automatic=True)
    apply(policy, damaged(0))
    apply(policy, reread(0, round_number=1, open_frames=0))
    assert policy.current == 1765

    # The confirmed rate between them comes first.
    request = apply(policy, clean(20, 100))
    assert request is not None and request.requested_kbps == 2823

    request = policy.observe(clean(120, 170))
    assert request is not None
    assert request.reason == SpeedReason.ACCELERATION
    assert request.requested_kbps is None
    assert request.expected_kbps == 4234

    # Automatic read-back varies with position. Any increase within the
    # ceiling confirms it, and automatic mode is not requested again.
    assert policy.applied(request, 4200)
    assert policy.current == 4200
    assert policy.observe(clean(290, 10_000)) is None
    assert policy.enabled


def test_a_lowered_ceiling_excludes_automatic_mode() -> None:
    policy = RecoverySpeedPolicy(4234, (1765, 2823), automatic=True)
    first = trouble_at_the_ceiling(policy, CEILING_FAILURES - 1)
    assert policy.current == policy.ceiling == 4234

    request = apply(policy, damaged(first, 1))
    apply(policy, reread(first, 1, round_number=1, open_frames=0))

    assert request is not None
    assert request.requested_kbps == 1765
    assert request.ceiling_kbps == 2823
    assert policy.ceiling == 2823

    first = return_to_the_ceiling(policy, first + 1)
    assert apply(policy, clean(first, 10_000)) is None
    assert policy.current == 2823


def test_a_numeric_selection_only_returns_to_confirmed_rates() -> None:
    # The selected rate was reported by the drive but never confirmed.
    policy = RecoverySpeedPolicy(4234, (1765, 2823))
    apply(policy, damaged(0))
    apply(policy, reread(0, round_number=1, open_frames=0))
    assert policy.current == 1765

    request = apply(policy, clean(20, 100))

    assert request is not None and request.requested_kbps == 2823
    assert apply(policy, clean(120, 10_000)) is None
    assert policy.current == 2823


@pytest.mark.parametrize("reported", [None, 4224, 1409, 704])
def test_an_unconfirmed_reduction_stops_adaptation(reported: int | None) -> None:
    policy = RecoverySpeedPolicy(4224, RATES)
    request = policy.observe(damaged(0))
    assert request is not None and request.requested_kbps == 1408

    assert not policy.applied(request, reported)

    assert not policy.enabled
    assert policy.current == 4224
    assert policy.clean_interval == FIRST_INTERVAL
    assert policy.observe(reread(0, round_number=1, open_frames=40)) is None
    policy.finish()
    assert policy.evaluations == []


def test_a_rate_that_was_never_confirmed_is_not_accepted() -> None:
    policy = RecoverySpeedPolicy(4224, RATES)
    request = policy.observe(damaged(0))
    assert request is not None

    unconfirmed = replace(request, requested_kbps=2000, expected_kbps=2000)
    assert not policy.applied(unconfirmed, 2000)

    assert not policy.enabled
    assert policy.current == 4224


@pytest.mark.parametrize("reported", [None, 1765, 2823, 4500])
def test_automatic_mode_must_report_an_increase_within_the_ceiling(
    reported: int | None,
) -> None:
    policy = RecoverySpeedPolicy(4234, (1765, 2823), automatic=True)
    apply(policy, damaged(0))
    apply(policy, reread(0, round_number=1, open_frames=0))
    apply(policy, clean(20, 100))
    assert policy.current == 2823
    request = policy.observe(clean(120, 170))
    assert request is not None and request.requested_kbps is None

    assert not policy.applied(request, reported)

    assert not policy.enabled
    assert policy.current == 2823


@pytest.mark.parametrize(
    ("issued_as", "presented_as"),
    [
        (SpeedReason.RECOVERY, SpeedReason.ACCELERATION),
        (SpeedReason.ACCELERATION, SpeedReason.RECOVERY),
    ],
)
def test_a_confirmed_rate_in_the_wrong_direction_stops_adaptation(
    issued_as: SpeedReason, presented_as: SpeedReason
) -> None:
    policy = slowed()
    value = damaged(20)
    if issued_as == SpeedReason.ACCELERATION:
        value = clean(20, 100)
    request = policy.observe(value)
    assert request is not None and request.reason == issued_as

    # The rate is a confirmed choice, but on the other side of the current one.
    mislabelled = replace(request, reason=presented_as)
    assert not policy.applied(mislabelled, request.expected_kbps)

    assert not policy.enabled
    assert policy.current == 1408


def test_a_block_settled_by_rounds_made_ahead_does_not_count_as_clean() -> None:
    policy = slowed()
    assert apply(policy, clean(20, 60)) is None

    # The round of an earlier block settled this one before it was delivered,
    # so its only observation is already settled.
    assert apply(policy, reread(80, round_number=1, open_frames=0)) is None

    # The clean count starts again after it, and the interval is the one
    # lengthened by the reduction for sectors 0-19.
    assert apply(policy, clean(100, 169)) is None
    request = apply(policy, clean(269, 1))
    assert request is not None and request.reason == SpeedReason.ACCELERATION


def test_a_sector_of_the_block_at_hand_shows_how_its_reduction_read() -> None:
    policy = RecoverySpeedPolicy(4224, RATES)
    apply(policy, damaged(0))
    assert policy.current == 1408

    # The block failed outright and is read by sector at 1408. One sector's
    # reads still disagree there.
    sector = damaged(5, 1)
    request = apply(policy, sector)

    assert request is not None and request.requested_kbps == 704
    assert policy.evaluations[-1].reported_kbps == 1408
    assert policy.evaluations[-1].after == sector
    assert policy.evaluations[-1].effect == ProgressEffect.UNCHANGED


def test_a_block_read_by_sector_judges_its_reduction_when_it_settles() -> None:
    policy = RecoverySpeedPolicy(4224, RATES)
    before = replace(damaged(0), read_errors=2)
    apply(policy, before)

    # Every sector was read twice at 1408 and agreed.
    after = replace(
        before,
        attempt=before.attempt + 40,
        open_frames=0,
        settled=True,
    )
    assert apply(policy, after) is None
    policy.finish()

    assert [item.effect for item in policy.evaluations] == [ProgressEffect.IMPROVED]
    assert policy.evaluations[-1].after == after


def read_before_the_change(value: ReadObservation) -> ReadObservation:
    """The same observation, of reads made before the latest speed change."""
    return replace(value, at_current_speed=False)


def test_reads_made_before_a_reduction_do_not_reduce_the_rate_again() -> None:
    policy = RecoverySpeedPolicy(4224, RATES)
    apply(policy, damaged(0))
    assert policy.current == 1408

    # The next block's ordinary reads were made in the same sweep, at 4224.
    assert apply(policy, read_before_the_change(damaged(20))) is None
    assert policy.current == 1408

    # Its round at 1408 leaves frames open, which does call for less.
    request = apply(policy, reread(20, round_number=1, open_frames=40))
    assert request is not None and request.requested_kbps == 704


def test_reads_made_before_a_change_count_as_trouble() -> None:
    policy = slowed()
    assert apply(policy, clean(20, 60)) is None

    assert apply(policy, read_before_the_change(damaged(80))) is None
    apply(policy, reread(80, round_number=1, open_frames=0))

    # The clean count starts again after that block.
    assert apply(policy, clean(100, 169)) is None
    assert apply(policy, clean(269, 1)) is not None


def test_clean_audio_read_before_a_change_earns_no_higher_rate() -> None:
    policy = slowed()

    # The rest of the sweep was read at 4224, before the reduction.
    assert apply(policy, read_before_the_change(clean(20, 500))) is None
    assert policy.current == 1408

    # Counting starts with audio read at 1408.
    assert apply(policy, clean(520, 99)) is None
    request = apply(policy, clean(619, 1))
    assert request is not None and request.requested_kbps == 2816


def test_trouble_read_below_the_ceiling_does_not_lower_it() -> None:
    policy = RecoverySpeedPolicy(4224, RATES)
    first = trouble_at_the_ceiling(policy, CEILING_FAILURES - 1)
    assert policy.current == policy.ceiling

    # Delivered at the ceiling, but read at a lower rate before it rose.
    apply(policy, read_before_the_change(damaged(first, 1)))
    apply(policy, reread(first, 1, round_number=1, open_frames=0))

    assert policy.ceiling == 4224
    assert policy.ceiling_failures == CEILING_FAILURES - 1


def sweep(
    *, issued: int, failed: int, open_sectors: int, settled: bool
) -> ReadObservation:
    """The ordinary reads of a 100-sector sweep of five blocks."""
    return replace(
        damaged(0, 100),
        attempt=issued,
        limit=10,
        read_errors=failed,
        open_frames=open_sectors * FRAMES_PER_SECTOR,
        settled=settled,
        sweep=True,
    )


@pytest.mark.parametrize(
    ("failed_after", "effect"),
    [(0, ProgressEffect.IMPROVED), (1, ProgressEffect.UNCHANGED)],
)
def test_a_reduction_during_a_sweep_is_judged_by_the_rest_of_it(
    failed_after: int, effect: ProgressEffect
) -> None:
    policy = RecoverySpeedPolicy(4224, RATES)
    failing = sweep(issued=2, failed=2, open_sectors=40, settled=False)
    request = apply(policy, failing)
    assert request is not None
    assert request.requested_kbps == 1408
    assert request.trigger == "sweep_commands_failed"

    end = sweep(
        issued=10, failed=2 + failed_after, open_sectors=20 * failed_after, settled=True
    )
    assert apply(policy, end) is None

    assert policy.evaluations[-1].before == failing
    assert policy.evaluations[-1].after == end
    assert policy.evaluations[-1].effect == effect


def test_a_sweep_still_failing_at_the_lower_rate_is_slowed_again() -> None:
    policy = RecoverySpeedPolicy(4224, RATES)
    apply(policy, sweep(issued=2, failed=2, open_sectors=40, settled=False))

    request = apply(policy, sweep(issued=6, failed=4, open_sectors=20, settled=False))

    assert request is not None and request.requested_kbps == 704
    assert policy.evaluations[-1].effect == ProgressEffect.UNCHANGED
    # One troubled sweep lengthens the clean interval once.
    assert policy.clean_interval == FIRST_INTERVAL + BACKOFF
