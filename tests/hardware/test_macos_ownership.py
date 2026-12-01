"""Exclusive macOS reading preserves insertion checks and releases ownership."""

from dataclasses import replace
from typing import cast
from unittest.mock import Mock

import pytest
from support.scripted_drive import full_toc

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode, SpeedSession
from openaudiocopy.core.extraction.drive_control import DriveControl
from openaudiocopy.core.models.drive_speed import DriveSpeed, SpeedSettings
from openaudiocopy.core.models.units import SectorAddress, SectorCount
from openaudiocopy.devices.hardware import HardwareService
from openaudiocopy.devices.hardware.detection.speeds import find_selectable_speeds
from openaudiocopy.devices.hardware.macos.backend import MacOSBackend
from openaudiocopy.devices.hardware.macos.direct import DirectCd
from openaudiocopy.devices.hardware.macos.ioctl import NativeCd
from openaudiocopy.devices.hardware.macos.registry import RegistryDrive


class OwnedDrive:
    def __init__(self) -> None:
        self.drive = RegistryDrive("macos:90", "Reader", "disk7", "200", "1.0")
        self.devices = [self.drive]
        self.raw: list[Mock] = []
        self.direct = Mock(spec=DirectCd)
        self.direct.media_unchanged = True
        self.direct.cleanup_error = None
        self.direct.audio.return_value = bytes(2352)
        self.direct.close.side_effect = self.release
        self.direct.acquire.side_effect = self.acquire
        self.acquisitions = 0
        self.replacement: int | None = 201
        self.open_error: DeviceError | None = None
        self.backend = MacOSBackend(
            lambda _cancel: tuple(self.devices),
            self.open_raw,
            direct_opener=self.open_direct,
        )
        self.service = HardwareService(self.backend)

    def open_raw(self, _path: str) -> NativeCd:
        native = Mock(spec=NativeCd)
        native.toc.return_value = full_toc()
        self.raw.append(native)
        return cast(NativeCd, native)

    def open_direct(self, drive: RegistryDrive) -> DirectCd:
        assert drive == self.drive
        self.raw[-1].close.assert_called_once()
        return cast(DirectCd, self.direct)

    def acquire(self, media_id: int, bsd_name: str, _cancel: CancellationToken) -> None:
        assert media_id == 200 and bsd_name == "disk7"
        self.acquisitions += 1
        if self.open_error:
            raise self.open_error
        self.devices[0] = replace(self.drive, bsd_name=None, generation=None)

    def release(self) -> int | None:
        self.devices[0] = replace(self.drive, generation="201")
        return self.replacement


def test_background_load_does_not_take_ownership_but_audio_does() -> None:
    fixture = OwnedDrive()
    token = CancellationToken()
    loaded = fixture.service.load(fixture.drive.identifier, token)
    assert fixture.acquisitions == 0

    with loaded.open(loaded.layout.media_id) as session:
        for _ in range(2):
            block = session.read(SectorAddress(0), SectorCount(1), token)
            assert block.pcm == bytes(2352)
            assert not block.fresh and block.acquisition_id is None
        assert fixture.acquisitions == 1
        fixture.raw[-1].audio.assert_not_called()
        fixture.direct.close.assert_not_called()

    fixture.direct.close.assert_called_once()
    same = fixture.service.load(fixture.drive.identifier, token, current=loaded)
    assert same is loaded


@pytest.mark.parametrize("first", ["query", "set"])
def test_speed_operations_take_ownership_before_audio(first: str) -> None:
    fixture = OwnedDrive()
    fixture.direct.read_speed.return_value = DriveSpeed(4224, 8448)
    token = CancellationToken()
    loaded = fixture.service.load(fixture.drive.identifier, token)

    with loaded.open(loaded.layout.media_id) as session:
        assert isinstance(session, SpeedSession)
        if first == "query":
            assert session.read_speed(token) == DriveSpeed(4224, 8448)
        else:
            session.set_read_speed(1408, token)
            fixture.direct.set_read_speed.assert_called_once_with(1408, token)
        assert fixture.acquisitions == 1
        fixture.direct.audio.assert_not_called()
        fixture.raw[-1].read_speed.assert_not_called()
        fixture.raw[-1].set_read_speed.assert_not_called()

        session.read(SectorAddress(0), SectorCount(1), token)
        assert fixture.acquisitions == 1

    fixture.direct.close.assert_called_once()
    assert (
        fixture.service.load(fixture.drive.identifier, token, current=loaded) is loaded
    )


def direct_speeds(fixture: OwnedDrive) -> list[int | None]:
    current = 2823
    requests: list[int | None] = []

    def query(cancel: CancellationToken) -> DriveSpeed:
        cancel.check()
        return DriveSpeed(current_kbps=current, maximum_kbps=4224)

    def change(kbps: int | None, cancel: CancellationToken) -> None:
        nonlocal current
        cancel.check()
        requests.append(kbps)
        current = (
            4224
            if kbps is None
            else next(rate for rate in (704, 1408, 4224) if rate >= kbps)
        )

    fixture.direct.read_speed.side_effect = query
    fixture.direct.set_read_speed.side_effect = change
    return requests


@pytest.mark.parametrize("selected", [None, 1408])
def test_extraction_preparation_queries_and_restores_one_owned_transport(
    selected: int | None,
) -> None:
    fixture = OwnedDrive()
    requests = direct_speeds(fixture)
    token = CancellationToken()
    loaded = fixture.service.load(fixture.drive.identifier, token)

    with loaded.open(loaded.layout.media_id) as session:
        assert isinstance(session, SpeedSession)
        control = DriveControl(
            session,
            SpeedSettings(requested_kbps=selected, reduce_speed=True),
            lambda _: None,
        )
        control.prepare(token)
        assert control.report.initial == DriveSpeed(2823, 4224)
        expected_rates = (704, 1408, 4224) if selected is None else (704, 1408)
        expected_rate = 4224 if selected is None else selected
        assert control.report.available_rates == expected_rates
        assert fixture.acquisitions == 1
        fixture.direct.audio.assert_not_called()
        assert session.read_speed(token).current_kbps == expected_rate

        session.read(SectorAddress(0), SectorCount(1), token)
        assert control.restore()
        assert requests[-1] == selected
        assert session.read_speed(token).current_kbps == expected_rate
        fixture.raw[-1].read_speed.assert_not_called()
        fixture.raw[-1].set_read_speed.assert_not_called()

    fixture.direct.close.assert_called_once()


@pytest.mark.parametrize("selected", [None, 1408])
def test_detection_prepares_numeric_rates_before_any_audio(
    selected: int | None,
) -> None:
    fixture = OwnedDrive()
    requests = direct_speeds(fixture)
    token = CancellationToken()
    loaded = fixture.service.load(fixture.drive.identifier, token)

    with loaded.inspect(token) as session:
        control = DriveControl(
            session, SpeedSettings(requested_kbps=selected), lambda _: None
        )
        speeds = find_selectable_speeds(control, token, lambda: 0.0)
        assert speeds is not None
        assert speeds.rates == (704, 1408, 4224)
        assert {704, 1408, 4224} <= set(requests)
        assert requests[-1] is None
        assert fixture.acquisitions == 1
        fixture.direct.audio.assert_not_called()
        fixture.raw[-1].read_speed.assert_not_called()
        fixture.raw[-1].set_read_speed.assert_not_called()
        assert control.restore()
        assert requests[-1] == selected

    fixture.direct.close.assert_called_once()


def test_cancelled_speed_probe_restores_before_releasing_ownership() -> None:
    fixture = OwnedDrive()
    requests = direct_speeds(fixture)
    change = fixture.direct.set_read_speed.side_effect
    token = CancellationToken()
    loaded = fixture.service.load(fixture.drive.identifier, token)

    def interrupted(kbps: int | None, cancel: CancellationToken) -> None:
        change(kbps, cancel)
        if kbps == 1408:
            cancel.cancel()

    fixture.direct.set_read_speed.side_effect = interrupted
    with loaded.open(loaded.layout.media_id) as session:
        assert isinstance(session, SpeedSession)
        control = DriveControl(
            session, SpeedSettings(reduce_speed=True), lambda _: None
        )
        with pytest.raises(JobCancelled):
            control.prepare(token)
        assert token.cancelled
        assert requests[-2:] == [1408, None]
        assert session.read_speed(CancellationToken()).current_kbps == 4224
        fixture.direct.close.assert_not_called()

    fixture.direct.close.assert_called_once()
    assert (
        fixture.service.load(
            fixture.drive.identifier, CancellationToken(), current=loaded
        )
        is loaded
    )


def test_background_identity_and_media_queries_do_not_take_ownership() -> None:
    fixture = OwnedDrive()
    token = CancellationToken()
    fixture.service.discover(token)
    fixture.backend.drive_identity(fixture.drive.identifier, token)
    connection = fixture.backend.connect(fixture.drive.identifier, token)
    try:
        connection.identity(token)
        connection.media_generation(token)
        connection.media(token)
    finally:
        connection.close()

    assert fixture.acquisitions == 0
    fixture.direct.acquire.assert_not_called()
    fixture.direct.close.assert_not_called()
    fixture.raw[-1].close.assert_called_once()


@pytest.mark.parametrize("valid", [False, True])
def test_only_verified_release_links_the_new_physical_generation(valid: bool) -> None:
    fixture = OwnedDrive()
    fixture.replacement = 201 if valid else None
    token = CancellationToken()
    loaded = fixture.service.load(fixture.drive.identifier, token)
    with loaded.open(loaded.layout.media_id) as session:
        session.read(SectorAddress(0), SectorCount(1), token)

    next_disc = fixture.service.load(fixture.drive.identifier, token)
    assert (next_disc.layout.media_id == loaded.layout.media_id) is valid


def test_media_change_during_direct_command_refuses_returned_audio() -> None:
    fixture = OwnedDrive()
    token = CancellationToken()
    loaded = fixture.service.load(fixture.drive.identifier, token)

    def changed(*_args: object, **_kwargs: object) -> bytes:
        fixture.direct.media_unchanged = False
        fixture.replacement = None
        return bytes(2352)

    fixture.direct.audio.side_effect = changed
    with loaded.open(loaded.layout.media_id) as session:
        with pytest.raises(DeviceError) as caught:
            session.read(SectorAddress(0), SectorCount(1), token)
        assert caught.value.code == DeviceErrorCode.MEDIA_CHANGED

    fixture.direct.close.assert_called_once()


def test_failed_takeover_cannot_fall_back_to_the_closed_raw_handle() -> None:
    fixture = OwnedDrive()
    fixture.open_error = DeviceError(DeviceErrorCode.BUSY, "Disc is in use")
    token = CancellationToken()
    loaded = fixture.service.load(fixture.drive.identifier, token)

    with loaded.open(loaded.layout.media_id) as session:
        with pytest.raises(DeviceError) as caught:
            session.read(SectorAddress(0), SectorCount(1), token)
        assert caught.value.code == DeviceErrorCode.BUSY

        with pytest.raises(DeviceError) as closed:
            session.read(SectorAddress(0), SectorCount(1), token)
        assert closed.value.code == DeviceErrorCode.CLOSED
        fixture.raw[-1].audio.assert_not_called()


@pytest.mark.parametrize("operation", ["audio", "speed_query", "speed_set"])
def test_cancelled_acquisition_preserves_a_verified_same_disc_release(
    operation: str,
) -> None:
    fixture = OwnedDrive()
    token = CancellationToken()
    loaded = fixture.service.load(fixture.drive.identifier, token)

    def cancelled_acquisition(*_args: object) -> None:
        fixture.devices[0] = replace(fixture.drive, bsd_name=None, generation=None)
        raise JobCancelled("Cancelled during takeover")

    fixture.direct.acquire.side_effect = cancelled_acquisition
    with loaded.open(loaded.layout.media_id) as session, pytest.raises(JobCancelled):
        assert isinstance(session, SpeedSession)
        if operation == "speed_query":
            session.read_speed(token)
        elif operation == "speed_set":
            session.set_read_speed(None, token)
        else:
            session.read(SectorAddress(0), SectorCount(1), token)

    fixture.direct.close.assert_called_once()
    same = fixture.service.load(fixture.drive.identifier, token, current=loaded)
    assert same is loaded


def test_constructor_refusal_preserves_an_existing_generation_mapping(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixture = OwnedDrive()
    token = CancellationToken()
    loaded = fixture.service.load(fixture.drive.identifier, token)
    with loaded.open(loaded.layout.media_id) as session:
        session.read(SectorAddress(0), SectorCount(1), token)

    def refused(_drive: RegistryDrive) -> DirectCd:
        raise DeviceError(DeviceErrorCode.BUSY, "Cannot open the device interface")

    monkeypatch.setattr(fixture.backend, "_direct_opener", refused)
    with loaded.open(loaded.layout.media_id) as session, pytest.raises(DeviceError):
        session.read(SectorAddress(0), SectorCount(1), token)

    assert (
        fixture.service.load(fixture.drive.identifier, token, current=loaded) is loaded
    )


def test_remount_warning_does_not_replace_successful_audio(
    caplog: pytest.LogCaptureFixture,
) -> None:
    fixture = OwnedDrive()
    fixture.direct.cleanup_error = "Volume could not be mounted"
    token = CancellationToken()
    loaded = fixture.service.load(fixture.drive.identifier, token)
    with loaded.open(loaded.layout.media_id) as session:
        assert session.read(SectorAddress(0), SectorCount(1), token).pcm == bytes(2352)
    assert "Volume could not be mounted" in caplog.text
