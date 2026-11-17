"""Frozen faults from randomized comparison seed 2026102907."""

from dataclasses import replace

import pytest

from openaudiocopy.core.extraction.speed_policy import RecoverySpeedPolicy
from openaudiocopy.core.models.drive_speed import ProgressEffect
from openaudiocopy.core.models.recovery import RecoveryQuality

from .policy_benchmark import Case, Timing, run_case
from .test_adaptive_policy import observation, trouble

REGRESSIONS = (
    (
        Case(
            name="omission_medium_budget",
            fault="omission",
            sectors=257,
            bad_sectors=(0,),
            cutoff=1408,
            quality=RecoveryQuality.MEDIUM,
            pcm_seed=2026102915,
            packet_sectors=16,
        ),
        Timing(read_setup_seconds=0.003, query_seconds=0.012, set_seconds=0.2),
        1408,
    ),
    (
        Case(
            name="unplaced_reads_low_budget",
            fault="alignment",
            sectors=64,
            bad_sectors=(18,),
            cutoff=528,
            quality=RecoveryQuality.LOW,
            pcm_seed=2026103014,
            packet_sectors=4,
        ),
        Timing(read_setup_seconds=0.01, query_seconds=0.012, set_seconds=0.07),
        352,
    ),
    (
        Case(
            name="omission_low_budget",
            fault="omission",
            sectors=480,
            bad_sectors=(0,),
            cutoff=2112,
            quality=RecoveryQuality.LOW,
            pcm_seed=2026103055,
            packet_sectors=8,
        ),
        Timing(read_setup_seconds=0.001, query_seconds=0.002, set_seconds=0.2),
        1408,
    ),
    (
        Case(
            name="overshoot_after_ordering_failure",
            fault="omission",
            sectors=48,
            bad_sectors=(0,),
            cutoff=2816,
            quality=RecoveryQuality.MEDIUM,
            pcm_seed=2026103105,
            packet_sectors=2,
        ),
        Timing(read_setup_seconds=0.003, query_seconds=0.002, set_seconds=0.2),
        1408,
    ),
)


@pytest.mark.parametrize(
    ("case", "timing", "useful_rate"),
    REGRESSIONS,
    ids=[item[0].name for item in REGRESSIONS],
)
def test_recovery_keeps_its_budget_and_holds_a_useful_rate(
    case: Case, timing: Timing, useful_rate: int
) -> None:
    result = run_case(case, "adaptive", timing=timing)

    assert result.complete and result.exact_delivered_pcm
    assert result.maximum_attempts == 16
    assert result.missing_frames == result.unresolved_frames == 0
    assert min(result.recovery_rates) == useful_rate
    assert result.rate_trace[-1] == (None, 4224)


@pytest.mark.parametrize("seed", (11, 947, 2026103014))
@pytest.mark.parametrize("bad_sector", (18, 27, 34, 45, 50))
@pytest.mark.parametrize("packet_sectors", (2, 4, 8))
def test_unplaced_reads_do_not_hide_behind_agreeing_reads_at_other_positions(
    seed: int, bad_sector: int, packet_sectors: int
) -> None:
    case = Case(
        name="unplaced_reads_varied_positions",
        fault="alignment",
        sectors=64,
        bad_sectors=(bad_sector,),
        cutoff=528,
        quality=RecoveryQuality.LOW,
        pcm_seed=seed,
        packet_sectors=packet_sectors,
    )
    result = run_case(case, "adaptive")

    assert result.complete and result.exact_delivered_pcm
    assert result.maximum_attempts == case.quality.attempts
    assert result.missing_frames == result.unresolved_frames == 0
    assert result.recovery_rates and min(result.recovery_rates) <= case.cutoff
    assert result.rate_trace[-1] == (None, 4224)


def test_recent_matching_reads_hold_speed_despite_older_conflicting_reads() -> None:
    policy = RecoverySpeedPolicy(4224, (176, 484, 1936, 3872, 4224))
    trouble(policy)
    rate = policy.current

    for attempt in range(3, 16):
        value = replace(
            observation(attempt, deficit=3),
            recent_matching_reads=attempt - 2,
            ordering_unresolved=True,
        )
        assert policy.observe(value) is None
    policy.observe(observation(16, accepted=True, deficit=0, unresolved=0))

    assert policy.current == rate
    assert policy.evaluations[-1].effect == ProgressEffect.IMPROVED


def test_unchecked_ordering_does_not_claim_that_zero_value_deficit_is_ready() -> None:
    policy = RecoverySpeedPolicy(4224, (176, 484, 1936, 3872, 4224))
    first = replace(observation(1, deficit=0, unresolved=0), ordering_unresolved=None)
    assert policy.observe(first) is None
    assert policy.observe(replace(first, attempt=2, independent_reads=2)) is not None


def test_short_budget_widens_probe_while_a_new_majority_is_possible() -> None:
    policy = RecoverySpeedPolicy(4224, (176, 484, 1936, 3872, 4224))
    trouble(policy)
    for attempt in range(3, 7):
        request = policy.observe(observation(attempt))
        if request is not None:
            policy.applied(request, request.expected_kbps)

    assert policy.current == 484
    assert observation(6).remaining_attempts == 10


def test_known_close_rates_do_not_consume_the_reserved_majority_reads() -> None:
    policy = RecoverySpeedPolicy(4224, (704, 2816, 3168, 3520, 3872, 4224))
    trouble(policy)
    for attempt in range(3, 7):
        request = policy.observe(observation(attempt))
        if request is not None:
            policy.applied(request, request.expected_kbps)

    assert policy.current == 704


def test_smaller_failed_reads_continue_the_existing_speed_trial() -> None:
    policy = RecoverySpeedPolicy(4224, (176, 484, 1936, 3872, 4224))
    assert policy.observe(observation(1, sectors=16, unresolved=16 * 588)) is None
    request = policy.observe(observation(2, sectors=16, unresolved=16 * 588))
    assert request is not None
    policy.applied(request, request.expected_kbps)

    # Subdivision shrinks the unresolved interval but supplies no better reads.
    assert policy.observe(observation(3, sectors=8, unresolved=8 * 588)) is None
    request = policy.observe(observation(4, sectors=4, unresolved=4 * 588))

    assert request is not None and request.expected_kbps == 1936
    assert policy.evaluations[-1].effect == ProgressEffect.UNCHANGED
    assert policy.evaluations[-1].before.attempt == 2
    assert policy.evaluations[-1].after.attempt == 4


def test_smaller_reads_do_not_restart_the_initial_slowdown_interval() -> None:
    policy = RecoverySpeedPolicy(4224, (176, 484, 1936, 3872, 4224))
    assert policy.observe(observation(1, sectors=16, unresolved=16 * 588)) is None
    request = policy.observe(observation(2, sectors=8, unresolved=8 * 588))

    assert request is not None and request.expected_kbps == 3872
