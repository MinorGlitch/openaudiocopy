"""Probing confirms selectable rates without guessing from nominal multipliers."""

from collections.abc import Callable

import pytest
from support.drive_speed import SpeedBackend, SpeedConnection, damaged

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.devices import DeviceErrorCode
from openaudiocopy.core.extraction.drive_control import DriveControl
from openaudiocopy.core.extraction.speed_discovery import MAX_PROBES, discover_speeds
from openaudiocopy.core.models.drive_speed import DriveSpeed, SpeedReason, SpeedSettings
from openaudiocopy.devices.hardware import HardwareService


def test_upward_rounding_learns_reported_rates_before_recovery() -> None:
    calls: list[int] = []
    supported = (1765, 2823, 4234)

    def change(request: int, _cancel: CancellationToken) -> int:
        calls.append(request)
        return next(rate for rate in supported if rate >= request)

    choices = discover_speeds(4234, change, CancellationToken())

    assert choices.rates == supported
    assert not choices.detail
    # Every multiple below the ceiling is asked for once, and each answer the
    # drive rounded to is confirmed by requesting it directly.
    assert calls[:3] == [176, 1765, 352]
    assert len(calls) == len(range(176, 4234, 176)) + len(supported)
    assert len(calls) <= MAX_PROBES


def test_reported_rate_must_be_selectable_itself() -> None:
    calls: list[int] = []

    def change(request: int, _cancel: CancellationToken) -> int:
        calls.append(request)
        if request == 1936:
            return 2100
        return 1936 if request < 4000 else 4224

    choices = discover_speeds(4224, change, CancellationToken())

    assert choices.rates == (4224,)
    assert 1936 in calls
    assert len(calls) <= MAX_PROBES


def test_ignored_commands_do_not_establish_lower_rates() -> None:
    choices = discover_speeds(4224, lambda *_: 4224, CancellationToken())
    assert choices.rates == (4224,)


def test_probing_stops_at_deadline_with_only_confirmed_choices() -> None:
    now = 0.0
    calls: list[int] = []

    def change(request: int, _cancel: CancellationToken) -> int:
        nonlocal now
        calls.append(request)
        now += 3.0
        return request

    choices = discover_speeds(4224, change, CancellationToken(), clock=lambda: now)

    assert len(calls) == 5
    assert choices.rates == tuple(sorted(calls))
    assert choices.detail == "Read-speed probing reached its limit"


def test_cancellation_stops_probing_before_next_command() -> None:
    token = CancellationToken()
    calls: list[int] = []

    def change(request: int, _cancel: CancellationToken) -> int:
        calls.append(request)
        token.cancel()
        return request

    with pytest.raises(JobCancelled):
        discover_speeds(4224, change, token)
    assert len(calls) == 1


class VaryingRateConnection(SpeedConnection):
    automatic_queries = 0

    def read_speed(self, cancel: CancellationToken) -> DriveSpeed:
        value = super().read_speed(cancel)
        # An automatic read rate varies with position; it cannot expose the
        # requested mode. Numeric requests remain independently selectable.
        if self.source.requests and self.source.requests[-1] is None:
            self.automatic_queries += 1
            return DriveSpeed(current_kbps=self.source.rate - self.automatic_queries)
        return value


class VaryingRateBackend(SpeedBackend):
    def connect(
        self, identifier: str, cancel: CancellationToken
    ) -> VaryingRateConnection:
        connection = VaryingRateConnection(self)
        self.connections.append(connection)
        return connection


def with_control(
    backend: SpeedBackend,
    operation: Callable[[DriveControl, CancellationToken], None],
) -> None:
    token = CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, token)
    with drive.open(drive.layout.media_id, cancel=token) as session:
        control = DriveControl(
            session, SpeedSettings(reduce_speed=True), lambda _: None
        )
        try:
            operation(control, token)
        finally:
            control.restore()


def test_automatic_cleanup_does_not_restore_a_measured_rate_as_a_request() -> None:
    backend = VaryingRateBackend()
    for _ in range(2):
        with_control(backend, lambda control, token: control.prepare(token))
        assert backend.requests[-1] is None
        assert backend.rate == 4224


def test_cancelled_discovery_restores_automatic_with_live_token() -> None:
    backend = SpeedBackend()

    def prepare(control: DriveControl, token: CancellationToken) -> None:
        def cancel_probe() -> None:
            if backend.requests[-1] is not None:
                token.cancel()

        backend.after_speed = cancel_probe
        with pytest.raises(JobCancelled):
            control.prepare(token)
        assert backend.requests[-1] is None
        assert control.report.changes[-1].reason == SpeedReason.SELECTED

    with_control(backend, prepare)
    assert backend.requests[-1] is None
    assert backend.rate == 4224


def test_changing_automatic_rate_does_not_create_a_fictitious_policy_level() -> None:
    backend = VaryingRateBackend()

    def prepare(control: DriveControl, token: CancellationToken) -> None:
        control.prepare(token)
        assert control.current not in control.report.available_rates
        automatic_rate = control.current
        assert control.observes_recovery
        control.observe(damaged(0), token)
        recovery = control.report.changes[-1]
        assert recovery.reason == SpeedReason.RECOVERY
        assert recovery.requested_kbps in control.report.available_rates
        assert recovery.reported_kbps == recovery.requested_kbps
        assert automatic_rate is not None
        assert recovery.requested_kbps < automatic_rate

    with_control(backend, prepare)


def test_cancel_after_recovery_command_restores_selected_numeric_request() -> None:
    backend = SpeedBackend()
    token = CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, token)
    with drive.open(drive.layout.media_id, cancel=token) as session:
        control = DriveControl(
            session,
            SpeedSettings(requested_kbps=4224, reduce_speed=True),
            lambda _: None,
        )
        control.prepare(token)
        backend.after_speed = token.cancel
        with pytest.raises(JobCancelled):
            control.observe(damaged(0), token)

        assert backend.rate < 4224
        assert control.current is None
        assert control.restore()
        assert backend.rate == 4224
        assert backend.requests[-1] == 4224


def test_probe_command_count_is_bounded_when_every_confirmation_changes() -> None:
    calls: list[int] = []

    def change(request: int, _cancel: CancellationToken) -> int:
        calls.append(request)
        return request + 1

    choices = discover_speeds(4224, change, CancellationToken())
    assert len(calls) <= MAX_PROBES
    assert choices.rates == ()


def test_automatic_request_is_applied_when_current_speed_query_is_unavailable() -> None:
    backend = SpeedBackend()
    backend.rate = 704
    backend.query_error = DeviceErrorCode.UNSUPPORTED
    token = CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, token)
    with drive.open(drive.layout.media_id, cancel=token) as session:
        control = DriveControl(session, SpeedSettings(), lambda _: None)
        control.prepare(token)
        assert backend.requests == [None]
        assert backend.rate == 4224
        assert control.current is None
        assert control.restore()
        assert backend.requests == [None, None]


@pytest.mark.parametrize("selected", [2000, 3000])
def test_rounded_configured_request_is_accepted_for_preparation_and_cleanup(
    selected: int,
) -> None:
    backend = SpeedBackend()
    backend.after_speed = lambda: setattr(backend, "rate", 2823)
    token = CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, token)
    warnings: list[str] = []
    with drive.open(drive.layout.media_id, cancel=token) as session:
        control = DriveControl(
            session, SpeedSettings(requested_kbps=selected), warnings.append
        )
        control.prepare(token)
        assert control.restore()
        assert backend.requests == [selected, selected]
        assert all(change.command_accepted for change in control.report.changes)
        assert warnings == []


def test_matching_current_rate_does_not_replace_selecting_a_numeric_request() -> None:
    backend = SpeedBackend()
    backend.rate = 1408
    token = CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, token)
    with drive.open(drive.layout.media_id, cancel=token) as session:
        control = DriveControl(
            session, SpeedSettings(requested_kbps=1408), lambda _: None
        )
        control.prepare(token)
        assert backend.requests == [1408]
        assert control.restore()
        assert backend.requests == [1408, 1408]


def test_unsupported_automatic_command_does_not_leave_cleanup_pending() -> None:
    backend = SpeedBackend()
    backend.set_error = DeviceErrorCode.UNSUPPORTED
    token = CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, token)
    with drive.open(drive.layout.media_id, cancel=token) as session:
        control = DriveControl(session, SpeedSettings(), lambda _: None)
        control.prepare(token)
        assert backend.requests == [None]
        assert control.restore()
        assert backend.requests == [None]


def test_one_confirmed_rate_does_not_enable_an_unused_recovery_observer() -> None:
    backend = SpeedBackend()
    backend.ignore = True

    def prepare(control: DriveControl, token: CancellationToken) -> None:
        control.prepare(token)
        assert control.report.available_rates == (4224,)
        assert not control.observes_recovery

    with_control(backend, prepare)


@pytest.mark.parametrize("rounds_up", [True, False], ids=["up", "down"])
def test_every_rate_is_found_whichever_way_the_drive_rounds(rounds_up: bool) -> None:
    # 10x and 20x lie between the requests a sparse list of halvings makes.
    supported = (706, 1411, 1765, 2117, 2823, 3528, 4234)

    def change(request: int, _cancel: CancellationToken) -> int:
        if rounds_up:
            return next(rate for rate in supported if rate >= request)
        return max((rate for rate in supported if rate <= request), default=706)

    choices = discover_speeds(4234, change, CancellationToken())

    assert choices.rates == supported
    assert not choices.detail


def test_a_drive_without_lower_rates_reports_only_its_own() -> None:
    # A drive whose every request below 10x comes back as 10x, and whose
    # 20x lies between the requests that halving from 24x would make.
    supported = (1765, 2823, 3529, 4234)
    calls: list[int] = []

    def change(request: int, _cancel: CancellationToken) -> int:
        calls.append(request)
        return next(rate for rate in supported if rate >= request)

    choices = discover_speeds(4234, change, CancellationToken())

    assert choices.rates == supported
    assert min(calls) == 176


def test_the_lowest_rates_are_known_when_the_command_limit_ends_probing() -> None:
    ceiling = 200 * 176

    choices = discover_speeds(ceiling, lambda rate, _cancel: rate, CancellationToken())

    assert choices.rates == tuple(range(176, 176 * (MAX_PROBES + 1), 176))
    assert choices.detail == "Read-speed probing reached its limit"
