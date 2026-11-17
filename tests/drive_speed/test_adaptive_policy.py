"""Pure policy feedback: no PCM selection, device commands or wall-clock waits."""

from dataclasses import replace

import pytest

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.extraction.secure.agreement import assess_reads, compare_reads
from openaudiocopy.core.extraction.secure.alignment import Candidate
from openaudiocopy.core.extraction.speed_policy import RecoverySpeedPolicy
from openaudiocopy.core.models.drive_speed import ProgressEffect, SpeedReason
from openaudiocopy.core.models.recovery import ReadObservation
from openaudiocopy.core.models.units import (
    SampleFramePosition,
    SampleRange,
)


def observation(
    attempt: int,
    *,
    sector: int = 0,
    sectors: int = 1,
    deficit: int = 5,
    unresolved: int = 1,
    accepted: bool = False,
    recovering: bool = True,
) -> ReadObservation:
    return ReadObservation(
        source=SampleRange(
            SampleFramePosition(sector * 588),
            SampleFramePosition((sector + sectors) * 588),
        ),
        attempt=attempt,
        limit=16,
        elapsed_seconds=attempt * 0.1,
        independent_reads=attempt,
        placed_reads=attempt,
        minimum_support=max(0, 6 - deficit),
        maximum_deficit=deficit,
        unresolved_frames=unresolved,
        read_errors=0,
        alignment_failures=0,
        c2_marked_frames=0,
        recovering=recovering,
        accepted=accepted,
        ordering_unresolved=False if unresolved == 0 else None,
    )


def trouble(policy: RecoverySpeedPolicy, *, sector: int = 0) -> None:
    policy.observe(observation(1, sector=sector))
    request = policy.observe(observation(2, sector=sector))
    assert request is not None and request.reason == SpeedReason.RECOVERY
    policy.applied(request, request.expected_kbps)


def clean(policy: RecoverySpeedPolicy, sector: int, sectors: int) -> None:
    request = policy.observe(
        observation(
            2,
            sector=sector,
            sectors=sectors,
            deficit=0,
            unresolved=0,
            accepted=True,
            recovering=False,
        )
    )
    if request is not None:
        assert request.reason == SpeedReason.ACCELERATION
        assert request.expected_kbps <= policy.ceiling
        policy.applied(request, request.expected_kbps)


def test_clean_progress_accelerates_and_returning_trouble_increases_delay() -> None:
    policy = RecoverySpeedPolicy(4224, (176, 484, 1936, 3872, 4224))
    trouble(policy)
    lower = policy.current
    policy.observe(observation(16, accepted=True, deficit=0, unresolved=0))
    clean(policy, 1, 99)
    assert policy.current == lower
    clean(policy, 100, 1)
    assert policy.current == 4224

    trouble(policy, sector=101)
    policy.observe(observation(16, sector=101, accepted=True, deficit=0, unresolved=0))
    clean(policy, 102, 100)
    assert policy.current == lower
    clean(policy, 202, 70)
    assert policy.current == 4224


def test_backtracking_does_not_add_repeated_audio_to_acceleration_progress() -> None:
    policy = RecoverySpeedPolicy(4224, (176, 484, 1936, 3872, 4224))
    trouble(policy)
    lower = policy.current
    for _ in range(4):
        clean(policy, 1, 60)
    assert policy.current == lower
    clean(policy, 61, 40)
    assert policy.current == 4224


def test_ceiling_drops_after_nine_cumulative_at_ceiling_failures() -> None:
    policy = RecoverySpeedPolicy(4224, (176, 484, 1936, 3872, 4224))
    sector = 0
    for index in range(9):
        assert policy.current == 4224
        trouble(policy, sector=sector)
        policy.observe(
            observation(16, sector=sector, accepted=True, deficit=0, unresolved=0)
        )
        if index < 8:
            assert policy.ceiling == 4224
        length = policy.clean_required // 588
        clean(policy, sector + 1, length)
        sector += length + 1
    assert policy.ceiling == policy.current == 3872
    assert policy.ceiling_failures == 0


def test_improving_agreement_holds_rate_until_the_normal_vote_round() -> None:
    policy = RecoverySpeedPolicy(4224, (176, 484, 1936, 3872, 4224))
    trouble(policy)
    lower = policy.current
    for attempt in range(3, 16):
        deficit = max(0, 7 - attempt)
        assert (
            policy.observe(
                observation(attempt, deficit=deficit, unresolved=int(deficit > 0))
            )
            is None
        )
    policy.observe(observation(16, deficit=0, unresolved=0, accepted=True))
    assert policy.current == lower
    assert policy.evaluations[-1].effect == ProgressEffect.IMPROVED
    assert policy.evaluations[-1].elapsed_seconds > 0


def test_stalled_trial_is_measured_and_next_request_widens() -> None:
    policy = RecoverySpeedPolicy(4224, (176, 484, 1936, 3872, 4224))
    trouble(policy)
    assert policy.observe(observation(3)) is None
    request = policy.observe(observation(4))
    assert request is not None and request.expected_kbps == 1936
    assert policy.evaluations[-1].effect == ProgressEffect.UNCHANGED
    assert policy.evaluations[-1].after.independent_reads == 4
    assert policy.evaluations[-1].after.unresolved_frames == 1


def test_ignored_request_stops_adaptation_without_inventing_a_level() -> None:
    policy = RecoverySpeedPolicy(4224, (176, 484, 1936, 3872, 4224))
    policy.observe(observation(1))
    request = policy.observe(observation(2))
    assert request is not None
    policy.applied(request, 4224)
    assert not policy.enabled and policy.rates == {176, 484, 1936, 3872, 4224}
    assert policy.observe(observation(4)) is None


def test_tie_and_unplaced_reads_keep_the_existing_majority_deficit() -> None:
    a, b = Candidate(b"\x01\x02\x03\x04"), Candidate(b"\x05\x06\x07\x08")
    token = CancellationToken()
    deficits = []
    for pairs in range(6, 10):
        reads = [a, b] * pairs
        assessment = assess_reads(reads, 1, 6, token)
        deficits.append(assessment.maximum_deficit)
        assert assessment.minimum_support == pairs
        assert assessment.unresolved_frames == 1
        assert compare_reads(reads, 1, 6, token).pcm is None
    assert deficits == [1, 1, 1, 1]

    assessment = assess_reads([a] * 6 + [b] * 3, 1, 6, token, unplaced_reads=7)
    assert assessment.maximum_deficit == 3
    assert assessment.unresolved_frames == 1
    flagged = replace(a, c2=b"\x01")
    assert assess_reads([a] * 6 + [flagged] * 10, 1, 6, token).maximum_deficit == 0


def test_partial_agreement_is_diagnostic_and_never_published() -> None:
    first = b"\x01\x02\x03\x04"
    reads = [Candidate(first + b"\x05\x06\x07\x08")] * 2
    reads += [Candidate(first + b"\x09\x0a\x0b\x0c")] * 2
    token = CancellationToken()
    assessment = assess_reads(reads, 2, 6, token)
    assert assessment.minimum_support == 2 and assessment.maximum_deficit == 4
    assert assessment.unresolved_frames == 1
    assert assessment.comparison_pcm is None
    agreement = compare_reads(reads, 2, 6, token)
    assert agreement.pcm is None
    assert len(agreement.portions) == 1
    assert agreement.portions[0].pcm == first


def test_failed_ordering_round_allows_slowdown_despite_provisional_agreement() -> None:
    policy = RecoverySpeedPolicy(4224, (176, 484, 1936, 3872, 4224))
    for attempt in range(1, 16):
        value = replace(observation(attempt, deficit=0, unresolved=0), limit=64)
        assert policy.observe(value) is None

    rejected = replace(
        observation(16, deficit=0, unresolved=0), limit=64, rejected_rounds=1
    )
    request = policy.observe(rejected)
    assert request is not None and request.expected_kbps == 3872
    policy.applied(request, request.expected_kbps)
    assert policy.observe(replace(rejected, attempt=17)) is None
    request = policy.observe(replace(rejected, attempt=18))
    assert request is not None and request.expected_kbps == 1936
    assert policy.observe(replace(rejected, attempt=64)) is None


def test_entering_recovery_resets_the_two_read_deficit_baseline() -> None:
    policy = RecoverySpeedPolicy(4224, (176, 484, 1936, 3872, 4224))
    assert policy.observe(observation(1, deficit=1, recovering=False)) is None
    assert (
        policy.observe(
            replace(
                observation(2, deficit=5),
                independent_reads=1,
                placed_reads=1,
                nonfresh_reads=1,
            )
        )
        is None
    )
    assert (
        policy.observe(
            replace(
                observation(3, deficit=4),
                independent_reads=2,
                placed_reads=2,
                nonfresh_reads=1,
            )
        )
        is None
    )
    assert policy.current == 4224


@pytest.mark.parametrize("ordering", (None, False, True))
def test_unplaced_originals_need_ordering_evidence_before_value_progress_holds_speed(
    ordering: bool | None,
) -> None:
    policy = RecoverySpeedPolicy(4224, (176, 484, 1936, 3872, 4224))
    assert (
        policy.observe(
            replace(
                observation(1, deficit=6),
                placed_reads=0,
                alignment_failures=1,
                new_problem=True,
            )
        )
        is None
    )
    request = policy.observe(
        replace(
            observation(2, deficit=5),
            placed_reads=1,
            alignment_failures=1,
            ordering_unresolved=ordering,
        )
    )

    if ordering is False:
        assert request is None
    else:
        assert request is not None
        assert request.reason == SpeedReason.RECOVERY
        assert request.expected_kbps == 3872


def test_lowered_ceiling_applies_after_a_recovered_block_that_kept_improving() -> None:
    policy = RecoverySpeedPolicy(4224, (176, 484, 1936, 3872, 4224))
    trouble(policy)
    policy.observe(observation(16, accepted=True, deficit=0, unresolved=0))
    clean(policy, 1, 100)
    assert policy.current == 4224

    for index in range(8):
        sector = 101 + index
        assert policy.observe(observation(1, sector=sector, deficit=6)) is None
        for attempt in range(2, 8):
            assert (
                policy.observe(observation(attempt, sector=sector, deficit=7 - attempt))
                is None
            )
        request = policy.observe(
            observation(16, sector=sector, accepted=True, deficit=0, unresolved=0)
        )
        if index < 7:
            assert request is None
        else:
            assert request is not None
            assert request.trigger == "repeated_trouble_ceiling"
            policy.applied(request, request.expected_kbps)
            assert policy.current == policy.ceiling == 3872
