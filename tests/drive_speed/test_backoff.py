"""Recovery at the minimum speed cannot indefinitely postpone acceleration."""

import pytest

from openaudiocopy.core.extraction.speed_policy import RecoverySpeedPolicy
from openaudiocopy.core.models.drive_speed import SpeedReason

from .test_adaptive_policy import clean, observation, trouble


def at_minimum() -> RecoverySpeedPolicy:
    policy = RecoverySpeedPolicy(4234, (1765, 2823), automatic=True)
    trouble(policy)
    assert policy.observe(observation(3)) is None
    request = policy.observe(observation(4))
    assert request is not None and request.requested_kbps == 1765
    assert policy.applied(request, 1765)
    policy.observe(observation(16, accepted=True, deficit=0, unresolved=0))
    return policy


def recover_at_minimum(policy: RecoverySpeedPolicy, sector: int) -> None:
    assert policy.current == 1765
    assert policy.observe(observation(1, sector=sector)) is None
    assert policy.observe(observation(2, sector=sector)) is None
    assert (
        policy.observe(
            observation(16, sector=sector, accepted=True, deficit=0, unresolved=0)
        )
        is None
    )


def test_subdivision_keeps_one_backoff_for_the_parent_recovery() -> None:
    policy = RecoverySpeedPolicy(4234, (1765, 2823), automatic=True)
    assert policy.observe(observation(1, sectors=4)) is None
    request = policy.observe(observation(2, sectors=4))
    assert request is not None and request.requested_kbps == 2823
    assert policy.applied(request, 2823)
    assert policy.clean_interval == 170 * 588

    # The smaller request continues the parent's spent attempts and speed trial.
    assert policy.observe(observation(3, sector=1, sectors=2)) is None
    request = policy.observe(observation(4, sector=1, sectors=2))
    assert request is not None and request.requested_kbps == 1765
    assert policy.applied(request, 1765)
    assert policy.clean_interval == 170 * 588


@pytest.mark.parametrize("recovering_blocks", [1, 40])
def test_floor_trouble_preserves_bounded_return_to_selected_automatic_mode(
    recovering_blocks: int,
) -> None:
    policy = at_minimum()
    for sector in range(1, recovering_blocks + 1):
        recover_at_minimum(policy, sector)

    # Two reductions in one troubled block lengthen the interval only once.
    # Further trouble at the minimum rate resets progress, keeping this span.
    assert policy.clean_required == policy.clean_interval == 170 * 588
    assert policy.ceiling == 4234 and policy.ceiling_failures == 1
    first = recovering_blocks + 1
    clean(policy, first, 169)
    assert policy.current == 1765
    clean(policy, first + 169, 1)
    assert policy.current == 2823
    clean(policy, first + 170, 169)
    assert policy.current == 2823
    request = policy.observe(
        observation(
            3,
            sector=first + 339,
            accepted=True,
            recovering=False,
            deficit=0,
            unresolved=0,
        )
    )
    assert request is not None
    assert request.reason == SpeedReason.ACCELERATION
    assert request.requested_kbps is None and request.expected_kbps == 4234
    assert policy.applied(request, 4234)
    assert policy.clean_interval == 170 * 588


def test_floor_trouble_still_discards_preceding_clean_progress() -> None:
    policy = at_minimum()
    recover_at_minimum(policy, 1)
    clean(policy, 2, 169)
    assert policy.current == 1765

    recover_at_minimum(policy, 171)
    clean(policy, 172, 1)
    assert policy.current == 1765
    clean(policy, 173, 169)
    assert policy.current == 2823


@pytest.mark.parametrize("reported", [None, 4234, 2824, 4500])
def test_unconfirmed_reduction_does_not_increase_clean_interval(
    reported: int | None,
) -> None:
    policy = RecoverySpeedPolicy(4234, (1765, 2823), automatic=True)
    policy.observe(observation(1))
    request = policy.observe(observation(2))
    assert request is not None
    assert policy.clean_required == policy.clean_interval == 100 * 588

    assert not policy.applied(request, reported)
    assert not policy.enabled
    assert policy.current == 4234
    assert policy.clean_required == policy.clean_interval == 100 * 588


def test_ceiling_reduction_resets_interval_before_confirmed_decrease() -> None:
    policy = RecoverySpeedPolicy(4234, (1765, 2823), automatic=True)
    for sector in range(9):
        assert policy.observe(observation(1, sector=sector, deficit=6)) is None
        for attempt in range(2, 8):
            assert (
                policy.observe(observation(attempt, sector=sector, deficit=7 - attempt))
                is None
            )
        request = policy.observe(
            observation(16, sector=sector, accepted=True, deficit=0, unresolved=0)
        )
        if sector < 8:
            assert request is None and policy.current == policy.ceiling == 4234
        else:
            assert request is not None and request.requested_kbps == 2823
            assert policy.clean_interval == 100 * 588
            assert policy.applied(request, 2823)
            assert policy.current == policy.ceiling == 2823
            assert policy.clean_interval == 170 * 588
            assert policy.ceiling_failures == 0
