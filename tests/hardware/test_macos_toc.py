"""Darwin TOC transfers may include padding after the declared response."""

import ctypes
from types import SimpleNamespace

import pytest
from support.scripted_drive import full_toc

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode
from openaudiocopy.devices.hardware import HardwareService
from openaudiocopy.devices.hardware.macos.backend import MacOSBackend
from openaudiocopy.devices.hardware.macos.ioctl import READ_TOC, NativeCd, TocRequest
from openaudiocopy.devices.hardware.macos.registry import RegistryDrive
from openaudiocopy.devices.hardware.toc import MAX_TOC_BYTES, decode_toc


def native_response(data: bytes) -> NativeCd:
    def ioctl(_fd: int, command: int, payload: bytearray) -> None:
        assert command == READ_TOC
        request = TocRequest.from_buffer(payload)
        assert len(data) <= request.buffer_length
        ctypes.memmove(request.buffer, data, len(data))
        request.buffer_length = len(data)

    return NativeCd(42, ioctl)


@pytest.mark.parametrize("capacity", [len(full_toc()), 513, MAX_TOC_BYTES])
@pytest.mark.parametrize("padding_byte", [0, 0xFF])
def test_padded_toc_loads_through_hardware_service(
    monkeypatch: pytest.MonkeyPatch, capacity: int, padding_byte: int
) -> None:
    closed = []
    monkeypatch.setattr(
        "openaudiocopy.devices.hardware.macos.ioctl.os",
        SimpleNamespace(close=closed.append),
    )
    toc = full_toc()
    data = toc + bytes([padding_byte]) * (capacity - len(toc))
    drives = (RegistryDrive("macos:90", "Reader", "disk7", "200", "1.0"),)
    backend = MacOSBackend(
        lambda _cancel: drives, lambda _path: native_response(data), direct_opener=None
    )

    drive = HardwareService(backend).load("macos:90", CancellationToken())

    assert drive.layout == decode_toc(toc, drive.layout.media_id)
    assert closed == [42]


@pytest.mark.parametrize(
    "data",
    [
        b"",
        b"\x00\x02\x01",
        b"\x00\x00\x01\x01",
        b"\xff\xff\x01\x01",
        full_toc()[:-1],
    ],
)
def test_toc_requires_complete_declared_response(data: bytes) -> None:
    with pytest.raises(DeviceError) as caught:
        native_response(data).toc(CancellationToken())
    assert caught.value.code == DeviceErrorCode.INVALID_RESPONSE


def test_padding_does_not_repair_a_truncated_descriptor() -> None:
    toc = bytearray(full_toc())
    toc[:2] = (len(toc) - 3).to_bytes(2, "big")
    data = native_response(bytes(toc) + bytes(512)).toc(CancellationToken())

    with pytest.raises(DeviceError, match="Truncated full-TOC descriptor"):
        decode_toc(data, "disc")
