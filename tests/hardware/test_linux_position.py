"""Position commands through the actual Linux SG_IO packing boundary."""

import ctypes

import pytest
from support.native_harness import position_response

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode
from openaudiocopy.core.models.units import SectorAddress
from openaudiocopy.devices.hardware import mmc_position as mmc
from openaudiocopy.devices.hardware.linux.native import SG_IO, NativeCd, SgRequest


@pytest.mark.parametrize("play", [False, True])
def test_linux_no_data_commands_and_position_response(
    monkeypatch: pytest.MonkeyPatch, play: bool
) -> None:
    monkeypatch.setattr(mmc, "POSITION_POLL_SECONDS", 0)
    commands: list[int] = []

    def ioctl(fd: int, code: int, payload: int | bytearray) -> int:
        assert fd == 42 and code == SG_IO and isinstance(payload, bytearray)
        request = SgRequest.from_buffer(payload)
        command = ctypes.string_at(request.command, request.command_length)
        commands.append(command[0])
        if command[0] == 0x42:
            assert request.direction == -3 and request.data_length == 16
            data = position_response(949, status=0x13)
            ctypes.memmove(request.data, data, len(data))
        else:
            assert request.direction == -1 and request.data_length == 0
            assert request.data is None
        return 0

    reader = NativeCd(42, ioctl, max_transfer_bytes=64 * 2352)
    samples = reader.position_samples(
        SectorAddress(900), SectorAddress(950), CancellationToken(), play=play
    )
    assert len(samples) == (mmc.POSITION_POLLS if play else mmc.SEEK_POSITION_POLLS)
    assert all(sample.absolute == 949 for sample in samples)
    expected = (
        [0xA5, *([0x42] * mmc.POSITION_POLLS), 0x4E]
        if play
        else [0x2B, *([0x42] * mmc.SEEK_POSITION_POLLS)]
    )
    assert commands == expected


def test_linux_cancellation_after_play_still_sends_stop() -> None:
    token = CancellationToken()
    commands: list[int] = []

    def ioctl(_fd: int, _code: int, payload: int | bytearray) -> int:
        assert isinstance(payload, bytearray)
        request = SgRequest.from_buffer(payload)
        command = ctypes.string_at(request.command, request.command_length)
        commands.append(command[0])
        if command[0] == 0xA5:
            token.cancel()
        return 0

    with pytest.raises(JobCancelled):
        NativeCd(42, ioctl, max_transfer_bytes=2352).position_samples(
            SectorAddress(900), SectorAddress(950), token, play=True
        )
    assert commands == [0xA5, 0x4E]


def test_linux_command_permission_failure_is_explicit() -> None:
    def ioctl(_fd: int, _code: int, _payload: int | bytearray) -> int:
        raise PermissionError(1, "Operation not permitted")

    with pytest.raises(DeviceError) as caught:
        NativeCd(42, ioctl, max_transfer_bytes=2352).position_samples(
            SectorAddress(900), SectorAddress(950), CancellationToken(), play=True
        )
    assert caught.value.code == DeviceErrorCode.PERMISSION_DENIED
