"""Choose drive speeds from how secure reading is going, without device I/O."""

from dataclasses import dataclass
from typing import Protocol

from openaudiocopy.core.models.drive_speed import (
    ProgressEffect,
    SpeedEvaluation,
    SpeedReason,
    SpeedRequest,
    validate_rate,
)
from openaudiocopy.core.models.recovery import ReadObservation
from openaudiocopy.core.models.units import FRAMES_PER_SECTOR, SampleRange

INITIAL_CLEAN_SECTORS = 100
CLEAN_BACKOFF_SECTORS = 70
CEILING_FAILURES = 9


def reduced_rate(current: int, rates: frozenset[int] | tuple[int, ...]) -> int | None:
    """The rate recovery slows down to from the current one, if there is one.

    The highest rate at most half the current one, or the lowest when none is
    that low: a smaller step rarely changes how a damaged passage reads.
    """
    lower = [rate for rate in rates if rate < current]
    if not lower:
        return None

    return max((rate for rate in lower if rate <= current // 2), default=min(lower))


class SpeedPolicy(Protocol):
    enabled: bool
    evaluations: list[SpeedEvaluation]

    def observe(self, value: ReadObservation) -> SpeedRequest | None: ...

    def applied(self, request: SpeedRequest, reported_kbps: int | None) -> bool: ...

    def finish(self) -> None: ...


@dataclass(slots=True)
class _Trial:
    """A reduced rate, judged by the rounds read at it."""

    request: SpeedRequest
    rate: int
    latest: ReadObservation
    # Unknown until a round has voted: the ordinary reads report every frame
    # open, which gives the first round nothing to be compared with.
    fewest_open_frames: int | None
    progress: bool = False

    def record(self, value: ReadObservation) -> bool:
        """Note a round read at this rate and return whether it helped."""
        if self.fewest_open_frames is None:
            helped = value.open_frames == 0
            self.fewest_open_frames = value.open_frames
        else:
            helped = value.open_frames < self.fewest_open_frames
            self.fewest_open_frames = min(self.fewest_open_frames, value.open_frames)

        self.latest = value
        self.progress |= helped
        return helped


class RecoverySpeedPolicy:
    """Slow down while a block needs rereading, then cautiously rise again.

    A block that is about to be reread gets at most half the rate, and so does
    every round that fails to help, and a sweep whose commands keep failing.
    Clean audio restores speed step by step, up to a ceiling that repeated
    trouble lowers. Reads made before the latest speed change say nothing
    about the current rate: they count as trouble, but neither lower nor
    raise it.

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
        # The block the current observation belongs to: itself, or the block
        # whose sectors are being read one by one.
        self._block: SampleRange | None = None
        self._troubled = False
        self._backoff_applied = False
        self._trial: _Trial | None = None

    def observe(self, value: ReadObservation) -> SpeedRequest | None:
        if not self.enabled:
            return None
        if value.source != self._source:
            self._begin_block(value)

        stalled = True
        if self._trial is not None and value.at_current_speed:
            stalled = not self._trial.record(value)

        if value.rounds or not value.settled:
            # The block needed rereading. Rounds made while an earlier block
            # was reread can settle it before its first observation.
            self._record_trouble(at_current_speed=value.at_current_speed)
        if value.settled:
            return self._settled(value)

        # The block is about to be reread.
        self._clean_frames = 0
        if not value.at_current_speed or not stalled:
            return None
        return self._reduce(value)

    def _begin_block(self, value: ReadObservation) -> None:
        trial = self._trial
        current = self._source
        if (
            trial is not None
            and current is not None
            and value.at_current_speed
            and current.start <= value.source.start
            and value.source.end <= current.end
        ):
            # A block read sector by sector reports its damaged sectors on
            # their own. Their ordinary reads were made at the trial's rate.
            trial.record(value)
        self._finish_trial()
        if self._last_end != value.source.start:
            self._clean_frames = 0

        self._source = value.source
        self._troubled = False
        block = self._block
        if (
            block is None
            or value.source.start < block.start
            or block.end < value.source.end
        ):
            # The sectors of a block that is read one by one share its single
            # backoff, as a failed block has one in EAC.
            self._block = value.source
            self._backoff_applied = False

    def _record_trouble(self, *, at_current_speed: bool) -> None:
        if self._troubled:
            return
        self._troubled = True
        self.clean_required = self.clean_interval

        at_ceiling = self.current == self.ceiling or (
            self._automatic_active and self.ceiling == self._automatic_kbps
        )
        if not at_ceiling or not at_current_speed:
            # Trouble read at another rate says nothing about the ceiling.
            return

        self.ceiling_failures += 1
        lower = [rate for rate in self.rates if rate < self.ceiling]
        if self.ceiling_failures >= CEILING_FAILURES and lower:
            self.ceiling = max(lower)
            self.ceiling_failures = 0
            self.clean_interval = INITIAL_CLEAN_SECTORS * FRAMES_PER_SECTOR

    def _reduce(self, value: ReadObservation) -> SpeedRequest | None:
        target = reduced_rate(self.current, self.rates)
        if target is None:
            return None

        trigger = "rereading_stalled"
        if value.sweep:
            trigger = "sweep_commands_failed"

        self._finish_trial()
        return SpeedRequest(
            requested_kbps=target,
            expected_kbps=target,
            reason=SpeedReason.RECOVERY,
            ceiling_kbps=self.ceiling,
            observation=value,
            trigger=trigger,
        )

    def _settled(self, value: ReadObservation) -> SpeedRequest | None:
        self._finish_trial()
        self._last_end = value.source.end
        # The next observation begins a block, even one that reads this audio again.
        self._source = None
        if value.source == self._block:
            # Its sectors, if it was read one by one, settled before it.
            self._block = None

        if self._troubled or value.problem or not value.at_current_speed:
            # Only clean audio read at the current rate earns a higher one.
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
        if request.reason == SpeedReason.RECOVERY:
            # Trouble at the lowest selectable rate still resets clean progress,
            # but cannot keep postponing acceleration without another reduction.
            if not self._backoff_applied:
                self.clean_interval += CLEAN_BACKOFF_SECTORS * FRAMES_PER_SECTOR
                self._backoff_applied = True

            before = request.observation
            baseline = None
            if before.rounds:
                baseline = before.open_frames
            self._trial = _Trial(
                request=request,
                rate=reported_kbps,
                latest=before,
                fewest_open_frames=baseline,
            )
        return True

    def finish(self) -> None:
        self._finish_trial()

    def _finish_trial(self) -> None:
        trial = self._trial
        if trial is None:
            return

        effect = ProgressEffect.UNCHANGED
        if trial.latest is trial.request.observation:
            effect = ProgressEffect.INSUFFICIENT
        elif trial.progress:
            effect = ProgressEffect.IMPROVED

        self.evaluations.append(
            SpeedEvaluation(
                requested_kbps=trial.request.requested_kbps,
                reported_kbps=trial.rate,
                reason=trial.request.reason,
                before=trial.request.observation,
                after=trial.latest,
                effect=effect,
            )
        )
        self._trial = None
