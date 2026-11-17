"""Choose drive speeds from read agreement and retry progress, without device I/O."""

from dataclasses import dataclass
from typing import Protocol

from openaudiocopy.core.models.drive_speed import (
    ProgressEffect,
    SpeedEvaluation,
    SpeedReason,
    SpeedRequest,
    validate_rate,
)
from openaudiocopy.core.models.recovery import RECOVERY_AGREEMENTS, ReadObservation
from openaudiocopy.core.models.units import FRAMES_PER_SECTOR, SampleRange

INITIAL_CLEAN_SECTORS = 100
CLEAN_BACKOFF_SECTORS = 70
CEILING_FAILURES = 9
MIN_TRIAL_READS = 2


class SpeedPolicy(Protocol):
    enabled: bool
    evaluations: list[SpeedEvaluation]

    def observe(self, value: ReadObservation) -> SpeedRequest | None: ...

    def applied(self, request: SpeedRequest, reported_kbps: int | None) -> bool: ...

    def finish(self) -> None: ...


def improved(before: ReadObservation, after: ReadObservation) -> bool:
    """Increasing counts alone cannot distinguish a growing tie from progress."""
    return (
        (after.accepted and not before.accepted)
        or after.maximum_deficit < before.maximum_deficit
        or after.unresolved_frames < before.unresolved_frames
        or after.recent_matching_reads > max(1, before.recent_matching_reads)
        or (before.ordering_unresolved is True and after.ordering_unresolved is False)
    )


def decision_reads(value: ReadObservation) -> int:
    """Fresh acquisitions and failed commands, excluding cached observations."""
    return value.attempt - value.nonfresh_reads


@dataclass(slots=True)
class _Trial:
    request: SpeedRequest
    rate: int
    baseline: ReadObservation
    latest: ReadObservation
    progress: bool = False


class RecoverySpeedPolicy:
    """Hold useful reads, explore lower rates when stalled, then cautiously rise.

    Numeric rates were selected and read back during session preparation.
    Acceleration may also restore the selected automatic mode. Its reported
    rate does not become a numeric request or bypass a reduced ceiling.
    """

    def __init__(
        self, current_kbps: int, rates: tuple[int, ...], automatic: bool = False
    ) -> None:
        validate_rate(current_kbps)
        for rate in rates:
            validate_rate(rate)
        # Automatic mode can report a rate that cannot be selected numerically.
        # Keep that starting rate separate from the confirmed request choices.
        self.current = self.ceiling = current_kbps
        self._automatic_kbps = current_kbps if automatic else None
        self._automatic_active = automatic
        self.rates = frozenset(rate for rate in rates if rate <= current_kbps)
        self.enabled = any(rate < current_kbps for rate in self.rates)
        self.evaluations: list[SpeedEvaluation] = []
        self.ceiling_failures = 0
        self.clean_interval = INITIAL_CLEAN_SECTORS * FRAMES_PER_SECTOR
        self.clean_required = self.clean_interval
        self._clean_frames = 0
        self._last_end: int | None = None
        self._source: SampleRange | None = None
        self._best_deficit = 0
        self._last_progress_at = 0
        self._trouble_recorded = False
        self._backoff_applied = False
        self._block_accepted = False
        self._trial: _Trial | None = None
        self._nonfresh_reads = 0
        self._recovering = False
        self._recent_matches = 0

    def observe(self, value: ReadObservation) -> SpeedRequest | None:
        if not self.enabled:
            return None
        if value.source != self._source or value.attempt == 1:
            self._begin_block(value)
        nonfresh = value.nonfresh_reads > self._nonfresh_reads
        self._nonfresh_reads = value.nonfresh_reads

        if self._trial is not None:
            self._trial.latest = value
            self._trial.progress |= improved(self._trial.baseline, value)

        if value.accepted:
            return self._accepted(value)
        if not value.recovering:
            self._remember_progress(value)
            return None

        self._clean_frames = 0
        if not nonfresh and decision_reads(value) >= 2:
            self._record_trouble()
        progress = self._remember_progress(value)
        if nonfresh:
            return None  # Speed changes cannot establish cache independence.
        if value.attempt < 2 or value.remaining_attempts < MIN_TRIAL_READS:
            return None
        if (
            value.unresolved_frames == 0
            and value.rejected_rounds == 0
            and value.ordering_unresolved is False
        ):
            # Both values and ordering have been checked. Wait for the ordinary
            # acceptance round instead of spending more commands on these reads.
            return None

        initial_disagreement = decision_reads(value) == 2 and not progress
        stalled = decision_reads(value) - self._last_progress_at >= MIN_TRIAL_READS
        if (
            (self._trial is not None or value.pcm_disagreement)
            and value.new_problem
            and not progress
        ):
            # A fresh contradiction can end an apparent improvement (for
            # example, corruption repeating in pairs). A clean child can close
            # the trial while its sibling remains damaged. PCM disagreement
            # must still end that sibling's apparent progress; an isolated
            # command failure alone retains the ordinary stall interval.
            stalled = True
        if not initial_disagreement and not stalled:
            return None
        if self._trial is not None:
            observations = decision_reads(value) - decision_reads(
                self._trial.request.observation
            )
            if observations < MIN_TRIAL_READS:
                return None

        return self._reduce(value)

    def _begin_block(self, value: ReadObservation) -> None:
        if (
            self._source is not None
            and self._recovering
            and not self._block_accepted
            and value.recovering
            and value.attempt > 1
            and self._source.start <= value.source.start
            and value.source.end <= self._source.end
            and value.source != self._source
        ):
            # A failed request can be divided without replenishing its retry
            # budget. Keep the active speed trial and its stalled-read count.
            # Fewer frames alone must not count as improved recovery.
            self._source = value.source
            self._best_deficit = value.maximum_deficit
            self._recent_matches = value.recent_matching_reads
            if self._trial is not None:
                self._trial.baseline = value
            return

        self._finish_trial()
        if self._last_end != value.source.start:
            self._clean_frames = 0
        self._source = value.source
        self._best_deficit = value.maximum_deficit
        self._last_progress_at = 0
        self._trouble_recorded = False
        self._backoff_applied = False
        self._block_accepted = False
        self._nonfresh_reads = 0
        self._recovering = False
        self._recent_matches = 0

    def _remember_progress(self, value: ReadObservation) -> bool:
        if value.recovering and not self._recovering:
            # Clean confirmation and recovery require different vote counts.
            # A deficit measured against clean reads cannot remain the baseline
            # after entering the six-agreement recovery path.
            self._recovering = True
            self._best_deficit = value.maximum_deficit
            self._last_progress_at = decision_reads(value)
            return False

        # A smaller value deficit is useful only if all originals are placed or
        # the full ordering check has succeeded. Otherwise an agreeing subset
        # can hide a growing group of unplaced, competing reads.
        # Recent placed sequences can still help overcome older conflicting reads.
        recent_progress = value.recent_matching_reads > max(1, self._recent_matches)
        self._recent_matches = value.recent_matching_reads
        progress = recent_progress or (
            value.ordering_unresolved is not True
            and (
                value.placed_reads == value.independent_reads
                or value.ordering_unresolved is False
            )
            and value.maximum_deficit < self._best_deficit
        )
        self._best_deficit = min(self._best_deficit, value.maximum_deficit)
        if progress:
            self._last_progress_at = decision_reads(value)
        return progress

    def _record_trouble(self) -> None:
        if not self._trouble_recorded:
            self._trouble_recorded = True
            self.clean_required = self.clean_interval
            if self.current == self.ceiling or (
                self._automatic_active and self.ceiling == self._automatic_kbps
            ):
                self.ceiling_failures += 1
                if self.ceiling_failures >= CEILING_FAILURES:
                    lower = [rate for rate in self.rates if rate < self.ceiling]
                    if lower:
                        self.ceiling = max(lower)
                        self.ceiling_failures = 0
                        self.clean_interval = INITIAL_CLEAN_SECTORS * FRAMES_PER_SECTOR

    def _reduce(self, value: ReadObservation) -> SpeedRequest | None:
        lower = [rate for rate in self.rates if rate < self.current]
        if not lower:
            return None
        stalled_trial = self._trial is not None
        target = max(lower)
        if stalled_trial:
            target = max(
                (rate for rate in lower if rate <= self.current // 2),
                default=min(lower),
            )

        # Leave room for a new strict majority after a short-budget probe, even
        # when earlier passages supplied several closely spaced confirmed rates.
        reserve = max(RECOVERY_AGREEMENTS, value.limit // 2 + 1)
        if stalled_trial and value.remaining_attempts < reserve + MIN_TRIAL_READS:
            bound = self.current // 4
            if target > bound:
                target = max(
                    (rate for rate in lower if rate <= bound), default=min(lower)
                )

        self._finish_trial()
        return SpeedRequest(
            requested_kbps=target,
            expected_kbps=target,
            reason=SpeedReason.RECOVERY,
            ceiling_kbps=self.ceiling,
            observation=value,
            trigger="recovery_stalled",
        )

    def _accepted(self, value: ReadObservation) -> SpeedRequest | None:
        if self._block_accepted:
            return None
        self._block_accepted = True
        self._finish_trial()
        self._last_end = value.source.end
        if self.current > self.ceiling:
            self._clean_frames = 0
            return SpeedRequest(
                requested_kbps=self.ceiling,
                expected_kbps=self.ceiling,
                reason=SpeedReason.RECOVERY,
                ceiling_kbps=self.ceiling,
                observation=value,
                trigger="repeated_trouble_ceiling",
            )
        if value.recovering:
            self._clean_frames = 0
            return None

        self._clean_frames += value.source.frames
        if (
            self.current >= self.ceiling
            or self._automatic_active
            or self._clean_frames < self.clean_required
        ):
            return None
        higher = [rate for rate in self.rates if self.current < rate <= self.ceiling]
        automatic = self._automatic_kbps
        if automatic is not None and self.current < automatic <= self.ceiling:
            higher.append(automatic)
        if not higher:
            return None
        target = min(higher)
        self._clean_frames = 0
        self.clean_required = self.clean_interval
        return SpeedRequest(
            requested_kbps=None if target == automatic else target,
            expected_kbps=target,
            reason=SpeedReason.ACCELERATION,
            ceiling_kbps=self.ceiling,
            observation=value,
            trigger="sustained_clean_audio",
        )

    def applied(self, request: SpeedRequest, reported_kbps: int | None) -> bool:
        automatic = request.requested_kbps is None
        if automatic:
            confirmed = (
                request.reason == SpeedReason.ACCELERATION
                and self._automatic_kbps is not None
                and request.expected_kbps == self._automatic_kbps
                and request.expected_kbps <= self.ceiling
                and reported_kbps is not None
            )
        else:
            confirmed = (
                reported_kbps == request.requested_kbps == request.expected_kbps
                and reported_kbps in self.rates
            )
        if not confirmed or reported_kbps is None:
            self.enabled = False
            return False
        direction_ok = reported_kbps < self.current
        if request.reason == SpeedReason.ACCELERATION:
            direction_ok = self.current < reported_kbps <= self.ceiling
        if not direction_ok:
            self.enabled = False
            return False

        self.current = reported_kbps
        self._automatic_active = automatic
        self._last_progress_at = decision_reads(request.observation)
        if request.reason == SpeedReason.RECOVERY:
            # Trouble at the lowest selectable rate still resets clean progress,
            # but cannot keep postponing acceleration without another reduction.
            if not self._backoff_applied:
                self.clean_interval += CLEAN_BACKOFF_SECTORS * FRAMES_PER_SECTOR
                self._backoff_applied = True
            self._best_deficit = request.observation.maximum_deficit
            self._recent_matches = request.observation.recent_matching_reads
            self._trial = _Trial(
                request=request,
                rate=reported_kbps,
                baseline=request.observation,
                latest=request.observation,
            )
        return True

    def finish(self) -> None:
        self._finish_trial()

    def _finish_trial(self) -> None:
        trial = self._trial
        if trial is None:
            return
        before, after = trial.request.observation, trial.latest
        effect = ProgressEffect.UNCHANGED
        if decision_reads(after) - decision_reads(before) < MIN_TRIAL_READS:
            effect = ProgressEffect.INSUFFICIENT
        elif trial.progress:
            effect = ProgressEffect.IMPROVED
        self.evaluations.append(
            SpeedEvaluation(
                requested_kbps=trial.request.requested_kbps,
                reported_kbps=trial.rate,
                reason=trial.request.reason,
                before=before,
                after=after,
                effect=effect,
            )
        )
        self._trial = None
