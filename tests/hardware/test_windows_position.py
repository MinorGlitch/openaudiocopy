"""Buffered SCSI ABI and optional command-handle lifetime beneath NativeCd."""

import ctypes
from types import SimpleNamespace
from typing import cast
from unittest.mock import Mock

import pytest

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode
from openaudiocopy.core.models.units import SectorAddress
from openaudiocopy.devices.hardware import mmc_position as mmc
from openaudiocopy.devices.hardware.windows import kernel
from openaudiocopy.devices.hardware.windows.position import (
    SCSI_PASS_THROUGH,
    PositionTransport,
    ScsiPassThrough,
)

from .native_fakes import WindowsHarness
from .position_fakes import position_response


class PositionHarness(WindowsHarness):
    def __init__(self) -> None:
        super().__init__()
        self.command_opens: list[str] = []
        self.commands: list[bytes] = []
        self.cancel_play: CancellationToken | None = None
        self.mutate_field: tuple[str, int] | None = None
        self.scsi_status = 0
        self.sense = b""
        self.truncate = False
        self.deny = False
        self.fail_close = False
        self.data_missing = False

    def open_commands(self, path: str) -> int:
        self.command_opens.append(path)
        if self.deny:
            raise DeviceError(DeviceErrorCode.PERMISSION_DENIED, "No command access")
        return 43

    def control(
        self,
        handle: int,
        command: int,
        payload: bytes,
        capacity: int,
        *,
        alignment: int = 1,
    ) -> bytes:
        if command != SCSI_PASS_THROUGH:
            assert handle == 42
            return super().control(
                handle, command, payload, capacity, alignment=alignment
            )

        assert handle == 43 and len(payload) == capacity
        response = bytearray(payload)
        request = ScsiPassThrough.from_buffer(response)
        assert request.length == 56 and request.sense_offset == 56
        assert request.timeout == 15
        assert request.path_id == request.target_id == request.lun == 0
        cdb = bytes(request.command[: request.command_length])
        self.commands.append(cdb)
        if cdb[0] == 0x42:
            assert request.direction == 1 and request.data_length == 16
            assert request.data_offset % alignment == 0
            response[request.data_offset : request.data_offset + 16] = (
                position_response(949, status=0x13)
            )
            returned = request.data_offset + 16
            if self.data_missing:
                returned -= 1
        else:
            assert request.direction == 2 and request.data_length == 0
            assert request.data_offset == 0
            returned = 56
        request.status = self.scsi_status
        request.sense_length = len(self.sense)
        if self.sense:
            response[56 : 56 + len(self.sense)] = self.sense
            returned = max(returned, 56 + len(self.sense))
        if self.mutate_field is not None:
            field, value = self.mutate_field
            setattr(request, field, value)
        if cdb[0] == 0xA5 and self.cancel_play is not None:
            self.cancel_play.cancel()
        return bytes(response[: 55 if self.truncate else returned])

    def close(self, handle: int) -> None:
        super().close(handle)
        if self.fail_close and handle == 43:
            raise DeviceError(DeviceErrorCode.DISCONNECTED, "Closing command handle")


def test_spt_abi_matches_win64_offsets_without_host_ulong() -> None:
    assert ctypes.sizeof(ScsiPassThrough) == 56
    assert ScsiPassThrough.data_length.offset == 12
    assert ScsiPassThrough.timeout.offset == 16
    assert ScsiPassThrough.data_offset.offset == 24
    assert ScsiPassThrough.sense_offset.offset == 32
    assert ScsiPassThrough.command.offset == 36


@pytest.mark.parametrize("play", [False, True])
def test_windows_command_handle_is_lazy_shared_and_closed(
    monkeypatch: pytest.MonkeyPatch, play: bool
) -> None:
    monkeypatch.setattr(mmc, "POSITION_POLL_SECONDS", 0)
    fixture = PositionHarness()
    reader = fixture.open(fixture.devices[0])
    assert fixture.command_opens == []
    for _ in range(2):
        results = reader.position_samples(
            SectorAddress(900), SectorAddress(950), CancellationToken(), play=play
        )
        assert len(results) == (mmc.POSITION_POLLS if play else mmc.SEEK_POSITION_POLLS)
        assert all(result.absolute == 949 for result in results)
    reader.close()
    reader.close()
    assert fixture.command_opens == [fixture.devices[0].path]
    assert fixture.closed == [43, 42]
    sequence = (
        [0xA5, *([0x42] * mmc.POSITION_POLLS), 0x4E]
        if play
        else [0x2B, *([0x42] * mmc.SEEK_POSITION_POLLS)]
    )
    assert [command[0] for command in fixture.commands] == sequence * 2


def test_windows_cancelled_play_uses_live_cleanup_token() -> None:
    fixture = PositionHarness()
    token = fixture.cancel_play = CancellationToken()
    reader = fixture.open(fixture.devices[0])
    with pytest.raises(JobCancelled):
        reader.position_samples(
            SectorAddress(900), SectorAddress(950), token, play=True
        )
    assert [cdb[0] for cdb in fixture.commands] == [0xA5, 0x4E]
    reader.close()
    assert fixture.closed == [43, 42]


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("length", 44),
        ("command_length", 16),
        ("direction", 0),
        ("data_offset", 1000),
        ("sense_offset", 0),
        ("sense_length", 65),
        ("data_length", 1),
    ],
)
def test_windows_rejects_changed_spt_lengths_and_offsets(
    field: str, value: int
) -> None:
    fixture = PositionHarness()
    fixture.mutate_field = field, value
    reader = fixture.open(fixture.devices[0])
    with pytest.raises(DeviceError) as caught:
        reader.position_samples(
            SectorAddress(900), SectorAddress(950), CancellationToken(), play=False
        )
    assert caught.value.code == DeviceErrorCode.INVALID_RESPONSE


@pytest.mark.parametrize(
    ("sense", "expected"),
    [
        (bytes.fromhex("72 05 20 00"), DeviceErrorCode.UNSUPPORTED),
        (bytes.fromhex("72 06 28 00"), DeviceErrorCode.MEDIA_CHANGED),
        (bytes.fromhex("72 02 3a 00"), DeviceErrorCode.NO_MEDIA),
        (b"", DeviceErrorCode.READ_FAILED),
    ],
)
def test_windows_checks_scsi_status_even_after_successful_ioctl(
    sense: bytes, expected: DeviceErrorCode
) -> None:
    fixture = PositionHarness()
    fixture.scsi_status, fixture.sense = 2, sense
    with pytest.raises(DeviceError) as caught:
        fixture.open(fixture.devices[0]).position_samples(
            SectorAddress(900), SectorAddress(950), CancellationToken(), play=False
        )
    assert caught.value.code == expected


def test_windows_missing_header_is_not_an_empty_position() -> None:
    fixture = PositionHarness()
    fixture.truncate = True
    with pytest.raises(DeviceError) as caught:
        fixture.open(fixture.devices[0]).position_samples(
            SectorAddress(900), SectorAddress(950), CancellationToken(), play=False
        )
    assert caught.value.code == DeviceErrorCode.INVALID_RESPONSE


def test_windows_spt_data_length_cannot_exceed_returned_bytes() -> None:
    fixture = PositionHarness()
    fixture.data_missing = True
    with pytest.raises(DeviceError) as caught:
        fixture.open(fixture.devices[0]).position_samples(
            SectorAddress(900), SectorAddress(950), CancellationToken(), play=False
        )
    assert caught.value.code == DeviceErrorCode.INVALID_RESPONSE


def test_windows_command_permission_does_not_close_the_audio_handle() -> None:
    fixture = PositionHarness()
    fixture.deny = True
    reader = fixture.open(fixture.devices[0])
    with pytest.raises(DeviceError) as caught:
        reader.position_samples(
            SectorAddress(900), SectorAddress(950), CancellationToken(), play=False
        )
    assert caught.value.code == DeviceErrorCode.PERMISSION_DENIED
    assert reader.generation(CancellationToken()) == "9000:10"
    reader.close()
    assert fixture.closed == [42]


def test_windows_closes_audio_handle_after_command_close_failure() -> None:
    fixture = PositionHarness()
    reader = fixture.open(fixture.devices[0])
    reader.position_samples(
        SectorAddress(900), SectorAddress(950), CancellationToken(), play=False
    )
    fixture.fail_close = True
    with pytest.raises(DeviceError):
        reader.close()
    assert fixture.closed == [43, 42]


def test_kernel_requests_write_access_only_for_optional_commands(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dll = SimpleNamespace(
        CreateFileW=Mock(return_value=43),
        DeviceIoControl=Mock(),
        CloseHandle=Mock(return_value=1),
    )
    monkeypatch.setattr(kernel, "load_library", lambda _name: cast(ctypes.CDLL, dll))
    api = kernel.KernelApi()
    path = r"\\?\cdrom#fixture"
    api.open(path)
    api.open_commands(path)
    assert [call.args for call in dll.CreateFileW.call_args_list] == [
        (path, 0x80000000, 3, None, 3, 0, None),
        (path, 0xC0000000, 3, None, 3, 0, None),
    ]


def test_position_transport_rejects_unbounded_request_before_io() -> None:
    fixture = PositionHarness()
    transport = PositionTransport(fixture, 43, 8)
    with pytest.raises(ValueError):
        transport.command(bytes(17), 16, CancellationToken())
    with pytest.raises(ValueError):
        transport.command(bytes(10), 17, CancellationToken())
    assert fixture.commands == []
