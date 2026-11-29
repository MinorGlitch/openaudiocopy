"""Session-scoped drive preparation and bounded recovery speed changes."""

import time
from collections.abc import Callable

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import (
    DeviceError,
    DeviceErrorCode,
    ReadSession,
    SpeedSession,
)
from openaudiocopy.core.models.drive_speed import (
    ControlStatus,
    DriveControlReport,
    DriveSpeed,
    SpeedChange,
    SpeedReason,
    SpeedSettings,
    SpinUpResult,
)
from openaudiocopy.core.models.recovery import ReadObservation
from openaudiocopy.core.models.units import SectorAddress, SectorCount

from .sequential import validate_read
from .speed_discovery import discover_speeds
from .speed_policy import RecoverySpeedPolicy, SpeedPolicy

SPIN_UP_SECONDS = 2.0
SPIN_UP_READS = 8
OPTIONAL_FAILURES = frozenset(
    (
        DeviceErrorCode.UNSUPPORTED,
        DeviceErrorCode.READ_FAILED,
        DeviceErrorCode.TIMEOUT,
        DeviceErrorCode.PERMISSION_DENIED,
        DeviceErrorCode.INVALID_RESPONSE,
    )
)


class DriveControl:
    def __init__(
        self,
        session: ReadSession,
        settings: SpeedSettings,
        notice: Callable[[str], None],
        *,
        clock: Callable[[], float] = time.monotonic,
        policy_factory: Callable[
            [int, tuple[int, ...], bool], SpeedPolicy
        ] = RecoverySpeedPolicy,
    ) -> None:
        self.session = session
        self.settings = settings
        self.notice = notice
        self.clock = clock
        self._policy_factory = policy_factory
        self.initial: DriveSpeed | None = None
        self.current: int | None = None
        self.changes: list[SpeedChange] = []
        self.spin_up: SpinUpResult | None = None
        self._needs_restore = False
        self._policy: SpeedPolicy | None = None
        self._available_rates: tuple[int, ...] = ()
        self._discovery_detail = ""

    @property
    def observes_recovery(self) -> bool:
        return self._policy is not None and self._policy.enabled

    def can_reduce_speed(self) -> bool:
        return (
            self.observes_recovery
            and self.current is not None
            and any(rate < self.current for rate in self._available_rates)
        )

    @property
    def report(self) -> DriveControlReport:
        return DriveControlReport(
            initial=self.initial,
            changes=tuple(self.changes),
            spin_up=self.spin_up,
            evaluations=tuple(self._policy.evaluations) if self._policy else (),
            available_rates=self._available_rates,
            discovery_detail=self._discovery_detail,
        )

    def prepare(self, cancel: CancellationToken) -> None:
        try:
            self.initial = self._query(cancel)
            self.current = self.initial.current_kbps
        except DeviceError as error:
            if error.code not in OPTIONAL_FAILURES:
                raise
            if self.settings.requested_kbps is not None:
                self.notice("The drive's current read speed could not be determined.")

        requested = self.settings.requested_kbps
        self.set_speed(requested, SpeedReason.SELECTED, cancel)
        if self.settings.reduce_speed and self.current is not None:
            allowed = None
            if isinstance(self.session, SpeedSession):
                allowed = self.session.allowed_read_speeds
            candidates = None
            if allowed is not None:
                candidates = tuple(
                    sorted((rate for rate in allowed if rate is not None), reverse=True)
                )
            try:
                choices = discover_speeds(
                    self.current,
                    self._probe,
                    cancel,
                    clock=self.clock,
                    candidates=candidates,
                )
                self._available_rates = choices.rates
                self._discovery_detail = choices.detail
            finally:
                # GET SPEED reports a current rate, not the previous request or
                # automatic mode. Reapply our known selection, never that snapshot.
                selected = self.set_speed(
                    requested,
                    SpeedReason.SELECTED,
                    CancellationToken(),
                )
            if self.current is not None and self._available_rates:
                automatic = (
                    requested is None
                    and selected.command_accepted
                    and (allowed is None or None in allowed)
                )
                self._policy = self._policy_factory(
                    self.current, self._available_rates, automatic
                )

    def _probe(self, rate: int, cancel: CancellationToken) -> int | None:
        result = self.set_speed(rate, SpeedReason.DISCOVERY, cancel)
        return result.reported_kbps

    def _query(self, cancel: CancellationToken) -> DriveSpeed:
        cancel.check()
        if not isinstance(self.session, SpeedSession):
            raise DeviceError(
                DeviceErrorCode.UNSUPPORTED, "Drive speed control is unavailable"
            )
        return self.session.read_speed(cancel)

    def set_speed(
        self, rate: int | None, reason: SpeedReason, cancel: CancellationToken
    ) -> SpeedChange:
        reported = None
        detail = ""
        status = ControlStatus.UNAVAILABLE
        previous = self.current
        previously_needed_restore = self._needs_restore
        try:
            cancel.check()
            if not isinstance(self.session, SpeedSession):
                raise DeviceError(
                    DeviceErrorCode.UNSUPPORTED, "Drive speed control is unavailable"
                )
            # Cancellation can arrive after the command has reached the device.
            self._needs_restore = True
            self.current = None
            effective = rate
            allowed = self.session.allowed_read_speeds
            if allowed and rate is not None and rate not in allowed:
                effective = next(
                    (
                        item
                        for item in sorted(item for item in allowed if item is not None)
                        if item >= rate
                    ),
                    None,
                )
                if effective is None:
                    raise DeviceError(
                        DeviceErrorCode.OUT_OF_RANGE,
                        "The requested speed exceeds the cache-tested read speeds. "
                        "Run Detect Read Features or choose a lower speed.",
                    )
            self.session.set_read_speed(effective, cancel)
            status = (
                ControlStatus.ACCEPTED if rate is None else ControlStatus.UNCONFIRMED
            )
            reported = self._query(cancel).current_kbps
            if reported is not None and rate is not None:
                if reported == rate:
                    status = ControlStatus.CONFIRMED
                elif reported == previous:
                    status = ControlStatus.UNCHANGED
                else:
                    status = ControlStatus.ROUNDED
        except DeviceError as error:
            if error.code not in OPTIONAL_FAILURES:
                raise
            detail = str(error)
            if (
                error.code == DeviceErrorCode.UNSUPPORTED
                and status == ControlStatus.UNAVAILABLE
            ):
                # Rejected commands cannot change the setting. Earlier accepted
                # or interrupted commands still need cleanup.
                self._needs_restore = previously_needed_restore
        finally:
            self.changes.append(
                SpeedChange(
                    reason=reason,
                    requested_kbps=rate,
                    reported_kbps=reported,
                    status=status,
                    detail=detail,
                )
            )

        self.current = reported
        result = self.changes[-1]
        if not result.command_accepted and reason != SpeedReason.DISCOVERY:
            self.notice(
                "The drive's read-speed request was not accepted."
                if reason != SpeedReason.RESTORE
                else "The configured read speed could not be restored."
            )
        return self.changes[-1]

    def observe(self, observation: ReadObservation, cancel: CancellationToken) -> bool:
        """Return whether a failed command should retry the same range at this speed."""
        if self._policy is None:
            return False
        request = self._policy.observe(observation)
        if request is None:
            return False
        previous = self.current
        result = self.set_speed(request.requested_kbps, request.reason, cancel)
        confirmed = result.reported_kbps
        if (
            not result.command_accepted
            or request.requested_kbps is not None
            and result.status != ControlStatus.CONFIRMED
        ):
            confirmed = None
        accepted = self._policy.applied(request, confirmed)
        if (
            not accepted
            and request.requested_kbps is None
            and result.command_accepted
            and previous is not None
        ):
            # Automatic readback can vary with position. If it did not establish
            # an increase within the active ceiling, return to the confirmed
            # numeric setting before reading more audio.
            restored = self.set_speed(previous, SpeedReason.RECOVERY, cancel)
            if restored.status != ControlStatus.CONFIRMED:
                raise DeviceError(
                    DeviceErrorCode.READ_FAILED,
                    "The previous read speed could not be restored after "
                    "an unconfirmed automatic-speed request.",
                )
        return accepted and request.reason == SpeedReason.RECOVERY

    def warm_up(
        self,
        reader: ReadSession,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
        *,
        end: SectorAddress,
    ) -> None:
        if not self.settings.spin_up:
            return
        if count <= 0 or end <= start:
            raise ValueError("Spin-up needs a nonempty readable audio interval")
        started = self.clock()
        position = start
        reads = 0
        detail = ""
        completed = False
        try:
            for _ in range(SPIN_UP_READS):
                cancel.check()
                if reads and self.clock() - started >= SPIN_UP_SECONDS:
                    break
                length = SectorCount(min(count, end - position))
                try:
                    block = reader.read(position, length, cancel)
                except DeviceError as error:
                    if error.code not in (
                        DeviceErrorCode.READ_FAILED,
                        DeviceErrorCode.TIMEOUT,
                    ):
                        raise
                    detail = str(error)
                    self.notice(
                        "Drive spin-up did not finish; continuing with normal reading."
                    )
                    return
                cancel.check()
                validate_read(block, position, length, reader.layout.media_id)
                reads += 1
                position = SectorAddress(position + length)
                if position == end:
                    position = start
                remaining = SPIN_UP_SECONDS - (self.clock() - started)
                if remaining <= 0:
                    break
                cancel.wait(min(SPIN_UP_SECONDS / SPIN_UP_READS, remaining))
            completed = True
        finally:
            self.spin_up = SpinUpResult(
                reads=reads,
                seconds=self.clock() - started,
                completed=completed,
                detail=detail,
            )

    def restore(self) -> bool:
        if self._policy is not None:
            self._policy.finish()
        if not self._needs_restore:
            return True
        selected = self.settings.requested_kbps
        # A cancelled job still owns this session until cleanup finishes. The
        # session's media check prevents applying the old setting to a new disc.
        try:
            restored = self.set_speed(
                selected, SpeedReason.RESTORE, CancellationToken()
            )
        except DeviceError:
            self.notice("The configured read speed could not be restored.")
            return False
        if restored.command_accepted:
            self._needs_restore = False
        return restored.command_accepted
