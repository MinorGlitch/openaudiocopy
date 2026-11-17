"""Independent Linux adapter regression probes."""

import ctypes
import stat
from pathlib import Path
from types import SimpleNamespace

import pytest

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode
from openaudiocopy.core.models.units import SectorAddress, SectorCount
from openaudiocopy.devices.hardware.linux.native import SG_IO, NativeCd, SgRequest


def test_supported_audio_request_fits_usb_storage_transfer_limit() -> None:
    """USB-storage normally limits one request to 240 512-byte sectors."""
    expected = b"\x02\x01\x04\x03" * (64 * 588)
    lengths = []

    def ioctl(_fd: int, code: int, payload: int | bytearray) -> int:
        assert code == SG_IO and isinstance(payload, bytearray)
        request = SgRequest.from_buffer(payload)
        lengths.append(request.data_length)
        if request.data_length > 240 * 512:
            # sg_io() performs this exact check before queuing the CDB.
            raise OSError(5, "Input/output error")
        command = ctypes.string_at(request.command, request.command_length)
        start = int.from_bytes(command[2:6], "big")
        count = int.from_bytes(command[6:9], "big")
        data = expected[start * 2352 : (start + count) * 2352]
        ctypes.memmove(request.data, data, len(data))
        return 0

    reader = NativeCd(42, ioctl, max_transfer_bytes=240 * 512)
    assert (
        reader.audio(SectorAddress(0), SectorCount(64), CancellationToken()) == expected
    )
    assert max(lengths) <= 240 * 512


def test_failed_limit_probe_closes_the_opened_descriptor(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from openaudiocopy.devices.hardware.linux import native
    from openaudiocopy.devices.hardware.linux.discovery import LinuxDevice

    closed = []
    device = LinuxDevice(
        "linux:fixture", "Fixture", "/dev/sr0", 11, 0, Path("/fixture")
    )
    monkeypatch.setattr(native, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setattr(
        native,
        "os",
        SimpleNamespace(
            open=lambda _path, _flags: 42,
            fstat=lambda _fd: SimpleNamespace(st_mode=stat.S_IFBLK, st_rdev=0),
            close=closed.append,
            major=lambda _device: 11,
            minor=lambda _device: 0,
            O_RDONLY=0,
            O_NONBLOCK=0,
            O_CLOEXEC=0,
            O_NOFOLLOW=0,
        ),
    )

    def unavailable(_path: Path) -> int:
        raise DeviceError(DeviceErrorCode.UNSUPPORTED, "Missing queue limits")

    monkeypatch.setattr(native, "transfer_limit", unavailable)
    with pytest.raises(DeviceError, match="Missing queue limits"):
        NativeCd.open(device)
    assert closed == [42]
