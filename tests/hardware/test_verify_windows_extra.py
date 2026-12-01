"""Independent Windows review: isolate an unrelated optical interface disappearing."""

import pytest
from support.native_harness import WindowsHarness
from support.windows_api import SetupFixture

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode
from openaudiocopy.core.models.units import SectorAddress, SectorCount
from openaudiocopy.devices.hardware import HardwareService
from openaudiocopy.devices.hardware.windows.discovery import SetupApi


class TwoInterfaces(SetupFixture):
    def __init__(
        self, monkeypatch: pytest.MonkeyPatch, stage: str, error_number: int
    ) -> None:
        super().__init__(monkeypatch)
        self.disappearing_index: int | None = None
        self.current = 0
        self.stage = stage
        self.error_number = error_number

    def enumerate(
        self,
        handle: int,
        _info: object,
        _guid: object,
        index: int,
        interface: object,
    ) -> int:
        self.current = index
        if index == 1 and self.disappearing_index == 1:
            return 1
        return super().enumerate(handle, _info, _guid, index, interface)

    def detail(
        self,
        _handle: int,
        _interface: object,
        buffer: object,
        size: int,
        required: object,
        info: object,
    ) -> int:
        stage = "detail" if size else "size"
        if self.current == self.disappearing_index and stage == self.stage:
            self.error = self.error_number
            return 0
        return super().detail(_handle, _interface, buffer, size, required, info)

    def instance(
        self,
        _handle: int,
        _info: object,
        buffer: object,
        size: int,
        required: object,
    ) -> int:
        if self.current == self.disappearing_index and self.stage == "identity":
            self.error = self.error_number
            return 0
        return super().instance(_handle, _info, buffer, size, required)


@pytest.mark.parametrize("stage", ["size", "detail", "identity"])
@pytest.mark.parametrize("error_number", [1167, 0xE000020B])
@pytest.mark.parametrize("disappearing_index", [0, 1])
def test_disappearing_interface_only_invalidates_its_own_session(
    monkeypatch: pytest.MonkeyPatch,
    stage: str,
    error_number: int,
    disappearing_index: int,
) -> None:
    setup = TwoInterfaces(monkeypatch, stage, error_number)
    token = CancellationToken()
    fixture = WindowsHarness()
    fixture.devices = list(SetupApi().devices(token))
    monkeypatch.setattr(fixture, "discover", lambda token: SetupApi().devices(token))
    drive = HardwareService(fixture.backend).load(fixture.devices[0].identifier, token)

    with drive.open(drive.layout.media_id) as session:
        setup.disappearing_index = disappearing_index
        if disappearing_index == 0:
            with pytest.raises(DeviceError) as caught:
                session.read(SectorAddress(0), SectorCount(1), token)
            assert caught.value.code == DeviceErrorCode.MEDIA_CHANGED
            assert fixture.requests == []

            setup.disappearing_index = None
            with pytest.raises(DeviceError) as caught:
                session.read(SectorAddress(0), SectorCount(1), token)
            assert caught.value.code == DeviceErrorCode.MEDIA_CHANGED
        else:
            assert (
                session.read(SectorAddress(0), SectorCount(1), token).pcm
                == fixture.raw[:2352]
            )

    assert len(fixture.closed) == len(fixture.opened)
