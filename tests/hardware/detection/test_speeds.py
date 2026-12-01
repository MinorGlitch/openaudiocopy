"""Detection finds the drive's speeds and tests its cache once, in automatic mode."""

from collections.abc import Callable
from dataclasses import replace

import pytest
from support.scripted_drive import DetectionBackend, DetectionConnection

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode, SpeedSession
from openaudiocopy.core.extraction.drive_control import DriveControl
from openaudiocopy.core.models.drive_speed import DriveSpeed, SpeedSettings
from openaudiocopy.core.models.units import SectorAddress, SectorCount
from openaudiocopy.devices.hardware import HardwareService
from openaudiocopy.devices.hardware.detection.model import (
    DriveRecord,
    Outcome,
    SelectableSpeeds,
)
from openaudiocopy.devices.hardware.detection.report import detection_document
from openaudiocopy.devices.hardware.detection.run import detect
from openaudiocopy.devices.hardware.detection.store import decode, encode
from openaudiocopy.devices.hardware.detection.strategy import configure
from openaudiocopy.devices.hardware.interfaces import AudioTransfer


class RateBackend(DetectionBackend):
    def __init__(self, *, large_cache_at_low_rate: bool = False) -> None:
        super().__init__()
        self.info = replace(self.info, max_read_sectors=SectorCount(64))
        self.rate = 704
        self.supported_rates = (704, 1408, 4224)
        self.large_cache_at_low_rate = large_cache_at_low_rate
        self.speed_requests: list[int | None] = []
        self.first_audio_rate: int | None = None
        # The speed request in force at each audio read; None is automatic.
        self.read_requests: list[int | None] = []
        self.reject_speed = False
        self.report_rate = True
        self.after_speed: Callable[[], None] = lambda: None

    def connect(self, identifier: str, cancel: CancellationToken) -> RateConnection:
        connection = RateConnection(self)
        self.connections.append(connection)
        return connection


class RateConnection(DetectionConnection):
    def __init__(self, backend: RateBackend) -> None:
        super().__init__(backend)
        self.rates = backend

    def read_speed(self, cancel: CancellationToken) -> DriveSpeed:
        cancel.check()
        return DriveSpeed(
            self.rates.rate if self.rates.report_rate else None,
            self.rates.supported_rates[-1],
        )

    def set_read_speed(self, request: int | None, cancel: CancellationToken) -> None:
        cancel.check()
        backend = self.rates
        backend.speed_requests.append(request)
        if backend.reject_speed:
            raise DeviceError(DeviceErrorCode.UNSUPPORTED, "No speed control")
        backend.rate = (
            backend.supported_rates[-1]
            if request is None
            else next(rate for rate in backend.supported_rates if rate >= request)
        )
        large = backend.rate == (704 if backend.large_cache_at_low_rate else 4224)
        backend.capacity = 80 if large else 3
        backend.read_ahead = 20 if large else 0
        backend.after_speed()
        cancel.check()

    def read_audio(
        self,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
        *,
        bypass_cache: bool,
        c2: bool,
    ) -> AudioTransfer:
        if self.rates.first_audio_rate is None:
            self.rates.first_audio_rate = self.rates.rate
        self.rates.read_requests.append(self.rates.speed_requests[-1])
        return super().read_audio(
            start, count, cancel, bypass_cache=bypass_cache, c2=c2
        )


@pytest.mark.parametrize("large_cache_at_low_rate", [False, True])
def test_the_cache_is_tested_once_and_every_confirmed_speed_reads_fresh(
    large_cache_at_low_rate: bool,
) -> None:
    # This drive's cache holds 80 sectors at one of its rates and 3 at the
    # others. The test runs in automatic mode only; the 512-sector minimum
    # used for reading is what covers the larger cache.
    backend = RateBackend(large_cache_at_low_rate=large_cache_at_low_rate)
    token = CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, token)

    result = detect(drive, token, clock=backend.clock, restore_speed=1408)

    assert backend.first_audio_rate == 4224
    assert backend.speed_requests[0] is None
    assert backend.speed_requests[-1] == backend.rate == 1408
    assert set(backend.read_requests) == {None}
    assert result.cache.rule is not None, result.cache.caching.reason
    configured = configure(drive, DriveRecord(result))

    with configured.open(drive.layout.media_id, cancel=token) as session:
        assert isinstance(session, SpeedSession)
        for number, rate in enumerate((704, 1408, 4224)):
            session.set_read_speed(rate, token)
            backend.cache.clear()
            target = SectorAddress(100 + number)
            backend.physical_reads[target] = 0
            backend.corrupt_first.add(target)
            first = session.read(target, SectorCount(1), token)
            fresh = session.read(target, SectorCount(1), token, bypass_cache=True)
            expected = backend.raw[target * 2352 : (target + 1) * 2352]
            assert first.pcm != expected
            assert fresh.fresh and fresh.pcm == expected


def test_unsupported_speed_control_leaves_the_speed_list_unknown() -> None:
    backend = DetectionBackend()
    token = CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, token)

    result = detect(drive, token, clock=backend.clock)

    assert result.cache.rule is not None
    assert result.selectable_speeds is None
    assert result.accurate_stream.outcome == Outcome.YES


def test_a_drive_that_does_not_report_its_speed_leaves_the_list_unknown() -> None:
    backend = RateBackend()
    backend.report_rate = False
    token = CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, token)

    result = detect(drive, token, clock=backend.clock)

    assert result.cache.rule is not None
    assert result.selectable_speeds is None
    assert backend.speed_requests == [None, None]


def test_cancellation_after_speed_command_restores_configured_request() -> None:
    backend = RateBackend()
    token = CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, token)
    backend.after_speed = token.cancel

    with pytest.raises(JobCancelled):
        detect(drive, token, clock=backend.clock, restore_speed=1408)

    assert backend.speed_requests == [None, 1408]
    assert backend.rate == 1408
    assert not backend.log
    assert all(connection.closed for connection in backend.connections)


def test_probing_that_runs_out_of_time_says_the_list_is_incomplete() -> None:
    backend = RateBackend()
    token = CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, token)

    def delayed_command() -> None:
        backend.elapsed += 2.1

    backend.after_speed = delayed_command
    result = detect(drive, token, clock=backend.clock)

    # Probing starts at the lowest rates and ran out of time before 4224.
    assert result.selectable_speeds is not None
    assert result.selectable_speeds.rates == (704, 1408)
    assert "limit" in result.selectable_speeds.detail
    assert result.cache.rule is not None, result.cache.caching.reason


def test_the_drives_selectable_speeds_are_saved_and_reported() -> None:
    backend = RateBackend()
    token = CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, token)

    result = detect(drive, token, clock=backend.clock)

    assert result.selectable_speeds == SelectableSpeeds(rates=(704, 1408, 4224))
    record = DriveRecord(result)
    assert decode(encode(record)) == record
    measurements = detection_document(record)["measurements"]
    assert isinstance(measurements, dict)
    assert measurements["selectable_speeds"] == {
        "rates": (704, 1408, 4224),
        "detail": "",
    }


def test_reading_confirms_and_reports_the_drives_detected_speeds() -> None:
    backend = RateBackend()
    token = CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, token)
    record = DriveRecord(detect(drive, token, clock=backend.clock))
    configured = configure(drive, record)
    before = len(backend.speed_requests)

    with configured.open(drive.layout.media_id, cancel=token) as session:
        control = DriveControl(
            session, SpeedSettings(reduce_speed=True), lambda _: None
        )
        control.prepare(token)
        assert control.restore()

    # The detected rates are confirmed, not every multiple requested again.
    assert control.report.selectable_rates == (704, 1408, 4224)
    assert control.report.available_rates == (704, 1408, 4224)
    assert set(backend.speed_requests[before:]) == {None, 704, 1408, 4224}


def test_a_nominal_selection_is_answered_by_the_drive_and_restored() -> None:
    backend = RateBackend()
    backend.supported_rates = (1765, 2823, 4234)
    backend.rate = 1765
    token = CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, token)
    result = detect(drive, token, clock=backend.clock)
    configured = configure(drive, DriveRecord(result))
    backend.speed_requests.clear()

    with configured.open(drive.layout.media_id, cancel=token) as session:
        control = DriveControl(
            session,
            SpeedSettings(requested_kbps=2112, reduce_speed=True),
            lambda _: None,
        )
        control.prepare(token)
        # The request is a minimum: this drive answers 12x with its 16x.
        assert backend.speed_requests[0] == 2112
        assert control.report.changes[0].requested_kbps == 2112
        assert control.report.changes[0].reported_kbps == 2823
        assert control.report.available_rates == (1765, 2823)
        assert control.restore()
        assert backend.speed_requests[-1] == 2112
        assert session.read(
            SectorAddress(100), SectorCount(1), token, bypass_cache=True
        ).fresh
