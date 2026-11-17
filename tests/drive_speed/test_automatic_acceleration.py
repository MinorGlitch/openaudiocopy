"""Return to the selected automatic mode without inventing a numeric rate."""

from collections.abc import Iterator
from contextlib import contextmanager

import pytest

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode
from openaudiocopy.core.extraction.drive_control import DriveControl
from openaudiocopy.core.extraction.speed_policy import RecoverySpeedPolicy
from openaudiocopy.core.models.drive_speed import DriveSpeed, SpeedReason, SpeedSettings
from openaudiocopy.core.models.units import SectorAddress, SectorCount
from openaudiocopy.devices.hardware import HardwareService
from openaudiocopy.devices.hardware.capabilities import CacheMethod, CacheRule

from .helpers import SpeedBackend, SpeedConnection
from .test_adaptive_policy import clean, observation, trouble


class AutomaticConnection(SpeedConnection):
    def read_speed(self, cancel: CancellationToken) -> DriveSpeed:
        cancel.check()
        backend = self.source
        assert isinstance(backend, AutomaticBackend)
        rate = backend.rate
        if backend.requests and backend.requests[-1] is None:
            rate = backend.automatic_rate
        return DriveSpeed(current_kbps=rate, maximum_kbps=5000)

    def set_read_speed(self, kbps: int | None, cancel: CancellationToken) -> None:
        cancel.check()
        backend = self.source
        assert isinstance(backend, AutomaticBackend)
        if kbps is not None and kbps not in (1765, 2823):
            raise DeviceError(DeviceErrorCode.UNSUPPORTED, "Not a numeric setting")
        backend.requests.append(kbps)
        if backend.set_error is not None:
            raise DeviceError(backend.set_error, "Scripted set error")
        if kbps is None:
            backend.rate = backend.automatic_rate or 4234
        else:
            backend.rate = kbps
        backend.after_speed()
        cancel.check()


class AutomaticBackend(SpeedBackend):
    def __init__(self) -> None:
        super().__init__()
        self.rate = 4234
        self.automatic_rate: int | None = 4234

    def connect(
        self, identifier: str, cancel: CancellationToken
    ) -> AutomaticConnection:
        connection = AutomaticConnection(self)
        self.connections.append(connection)
        return connection


@contextmanager
def controlled(
    backend: AutomaticBackend,
    settings: SpeedSettings | None = None,
) -> Iterator[tuple[DriveControl, CancellationToken]]:
    if settings is None:
        settings = SpeedSettings(reduce_speed=True)
    token = CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, token)
    drive = drive.with_cache_rule(
        CacheRule(CacheMethod.UNCACHED, tested_speeds=(None, 1765, 2823))
    )
    with drive.open(drive.layout.media_id, cancel=token) as session:
        control = DriveControl(session, settings, lambda _: None)
        try:
            control.prepare(token)
            yield control, token
        finally:
            control.restore()


def recovered(control: DriveControl, token: CancellationToken) -> None:
    control.observe(observation(1), token)
    control.observe(observation(2), token)
    control.observe(observation(3), token)
    control.observe(observation(4), token)
    control.observe(observation(16, accepted=True, deficit=0, unresolved=0), token)


def clean_audio(
    control: DriveControl,
    token: CancellationToken,
    sector: int,
    sectors: int = 200,
) -> None:
    control.observe(
        observation(
            3,
            sector=sector,
            sectors=sectors,
            accepted=True,
            deficit=0,
            unresolved=0,
            recovering=False,
        ),
        token,
    )


def test_hardware_session_accelerates_to_automatic_before_cleanup() -> None:
    backend = AutomaticBackend()
    with controlled(backend) as (control, token):
        assert control.report.available_rates == (1765, 2823)
        recovered(control, token)
        assert control.current == 1765
        clean_audio(control, token, 1)
        assert backend.requests[-1] == 2823
        clean_audio(control, token, 201)
        assert backend.requests[-1] is None
        assert control.current == 4234
        assert control.report.changes[-1].reason == SpeedReason.ACCELERATION
        assert control.observes_recovery
        block = control.session.read(SectorAddress(0), SectorCount(1), token)
        assert block.fresh and block.pcm == backend.raw[:2352]
        assert set(backend.requests) <= {None, 1765, 2823}
    assert control.report.changes[-1].reason == SpeedReason.RESTORE
    assert backend.requests[-1] is None


def test_automatic_rate_may_vary_without_repeated_acceleration_requests() -> None:
    backend = AutomaticBackend()
    with controlled(backend) as (control, token):
        recovered(control, token)
        clean_audio(control, token, 1)
        backend.automatic_rate = 4200
        clean_audio(control, token, 201)
        assert control.current == 4200
        assert backend.requests[-1] is None
        commands = len(backend.requests)
        clean_audio(control, token, 401, 1000)
        assert len(backend.requests) == commands
        assert control.observes_recovery


@pytest.mark.parametrize("reported", [None, 2823, 4500])
def test_unconfirmed_automatic_increase_returns_to_last_numeric_rate(
    reported: int | None,
) -> None:
    backend = AutomaticBackend()
    with controlled(backend) as (control, token):
        recovered(control, token)
        clean_audio(control, token, 1)
        backend.automatic_rate = reported
        clean_audio(control, token, 201)
        assert backend.requests[-2:] == [None, 2823]
        assert control.current == backend.rate == 2823
        assert not control.observes_recovery


def test_a_numeric_user_selection_never_accelerates_to_automatic() -> None:
    backend = AutomaticBackend()
    with controlled(backend, SpeedSettings(requested_kbps=2823, reduce_speed=True)) as (
        control,
        token,
    ):
        recovered(control, token)
        assert control.current == 1765
        clean_audio(control, token, 1, 1000)
        assert control.current == 2823
        clean_audio(control, token, 1001, 1000)
        assert None not in backend.requests
    assert backend.requests[-1] == 2823


def test_failed_return_from_unconfirmed_automatic_stops_reading() -> None:
    backend = AutomaticBackend()
    with controlled(backend) as (control, token):
        recovered(control, token)
        clean_audio(control, token, 1)
        backend.automatic_rate = 4500

        def reject_numeric_return() -> None:
            backend.set_error = DeviceErrorCode.READ_FAILED

        backend.after_speed = reject_numeric_return
        try:
            with pytest.raises(DeviceError, match="previous read speed") as raised:
                clean_audio(control, token, 201)
            assert raised.value.code == DeviceErrorCode.READ_FAILED
            assert backend.requests[-2:] == [None, 2823]
            assert control.current is None
            assert not control.observes_recovery
        finally:
            backend.set_error = None
            backend.after_speed = lambda: None
    assert backend.requests[-1] is None


def test_repeated_trouble_removes_automatic_from_the_recovery_ceiling() -> None:
    policy = RecoverySpeedPolicy(4234, (1765, 2823), automatic=True)
    sector = 0
    for index in range(9):
        assert policy.current == 4234
        trouble(policy, sector=sector)
        policy.observe(
            observation(16, sector=sector, accepted=True, deficit=0, unresolved=0)
        )
        length = policy.clean_required // 588
        clean(policy, sector + 1, length)
        sector += length + 1
        if index < 8:
            assert policy.current == 4234
    assert policy.current == policy.ceiling == 2823
    clean(policy, sector, 1000)
    assert policy.current == 2823


def test_cancelled_automatic_acceleration_restores_the_selected_mode() -> None:
    backend = AutomaticBackend()
    with controlled(backend) as (control, token):
        recovered(control, token)
        clean_audio(control, token, 1)
        backend.after_speed = token.cancel
        with pytest.raises(JobCancelled):
            clean_audio(control, token, 201)
        assert backend.requests[-1] is None
    assert backend.requests[-2:] == [None, None]
    assert control.report.changes[-1].reason == SpeedReason.RESTORE
