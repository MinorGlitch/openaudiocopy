"""Independent native-buffer to application discovery checks for all adapters."""

import ctypes
import os
from collections.abc import Callable
from dataclasses import replace

import pytest
from support.native_harness import LinuxHarness, WindowsHarness
from support.scripted_drive import full_toc
from support.subchannel import QDisc, track

from openaudiocopy.application.layout import discover_drive_layout
from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode
from openaudiocopy.core.models.disc import DiscLayout
from openaudiocopy.core.models.units import SectorAddress, SectorCount
from openaudiocopy.devices.hardware import HardwareService
from openaudiocopy.devices.hardware.linux.native import SG_IO, SgRequest
from openaudiocopy.devices.hardware.macos.backend import MacOSBackend
from openaudiocopy.devices.hardware.macos.ioctl import READ_CD, ReadRequest, TocRequest
from openaudiocopy.devices.hardware.macos.ioctl import NativeCd as MacOSCd
from openaudiocopy.devices.hardware.macos.registry import RegistryDrive
from openaudiocopy.devices.hardware.windows.abi import RAW_READ, RawReadInfo


def _disc() -> QDisc:
    return QDisc(
        DiscLayout(
            "expected",
            (
                track(1, 0, 4, (1, 0), (2, 2)),
                track(2, 4, 8, (0, 3), (1, 4), (2, 6)),
            ),
            SectorAddress(8),
        )
    )


class LinuxQ(LinuxHarness):
    def __init__(self) -> None:
        super().__init__()
        self.disc = _disc()

    def ioctl(self, fd: int, code: int, argument: int | bytearray) -> int:
        if code == SG_IO and isinstance(argument, bytearray):
            request = SgRequest.from_buffer(argument)
            command = ctypes.string_at(request.command, request.command_length)
            if command[0] == 0xBE and command[10] == 1:
                assert command[1] == command[9] == 0
                start = int.from_bytes(command[2:6], "big")
                count = int.from_bytes(command[6:9], "big")
                data = b"".join(
                    self.disc.packet(i) for i in range(start, start + count)
                )
                ctypes.memmove(request.data, data, len(data))
                self.after_read()
                return 0
        return super().ioctl(fd, code, argument)


class WindowsQ(WindowsHarness):
    def __init__(self) -> None:
        super().__init__()
        self.disc = _disc()

    def control(
        self,
        handle: int,
        command: int,
        payload: bytes,
        capacity: int,
        *,
        alignment: int = 1,
    ) -> bytes:
        if command == RAW_READ:
            request = RawReadInfo.from_buffer_copy(payload)
            assert request.track_mode == 5 and request.disk_offset % 2048 == 0
            start = request.disk_offset // 2048
            data = b"".join(
                bytes((0xEE,)) * 2352 + self.disc.packet(i)
                for i in range(start, start + request.sector_count)
            )
            assert len(data) == capacity
            self.after_read()
            return data
        return super().control(handle, command, payload, capacity, alignment=alignment)


class MacOSQ:
    def __init__(self) -> None:
        self.disc = _disc()
        self.devices = [RegistryDrive("macos:90", "Reader", "disk7", "200")]
        self.after_read: Callable[[], None] = lambda: None
        self.opened: list[MacOSCd] = []
        # These cases exercise the CD ioctl path. The direct SCSI owner needs the
        # native macOS module and a physical device.
        self.backend = MacOSBackend(
            lambda _cancel: tuple(self.devices),
            self.open,
            direct_opener=None,
        )

    def open(self, _path: str) -> MacOSCd:
        reader = MacOSCd(os.open(os.devnull, os.O_RDONLY), self.ioctl)
        self.opened.append(reader)
        return reader

    def change_media(self) -> None:
        self.devices[0] = replace(self.devices[0], generation="201")

    def ioctl(self, _fd: int, code: int, argument: bytearray) -> None:
        if code == READ_CD:
            read = ReadRequest.from_buffer(argument)
            assert read.sector_area == 0xF9 and read.sector_type == 0
            assert read.offset % 2448 == 0 and read.buffer_length % 2448 == 0
            start, count = read.offset // 2448, read.buffer_length // 2448
            data = b"".join(
                b"\xee" * 2352 + self.disc.packet(i)
                for i in range(start, start + count)
            )
            ctypes.memmove(read.buffer, data, len(data))
            self.after_read()
        else:
            toc = TocRequest.from_buffer(argument)
            data = full_toc()
            ctypes.memmove(toc.buffer, data, len(data))
            toc.buffer_length = len(data)


@pytest.mark.parametrize("factory", [LinuxQ, WindowsQ, MacOSQ])
def test_native_q_reaches_discovery_and_enriched_session(
    factory: type[LinuxQ | WindowsQ | MacOSQ],
) -> None:
    native = factory()
    token = CancellationToken()
    drive = HardwareService(native.backend).load(native.devices[0].identifier, token)
    result = discover_drive_layout(drive, token)
    assert result.complete and not result.issues
    assert result.layout.tracks == native.disc.truth.tracks
    assert not drive.layout.gaps_known
    enriched = drive.with_layout(result.layout)
    with enriched.inspect(token) as session:
        assert session.layout == result.layout
        assert session.read_subchannel(
            SectorAddress(3), SectorCount(1), token
        ) == native.disc.packet(3)


@pytest.mark.parametrize("factory", [LinuxQ, WindowsQ, MacOSQ])
@pytest.mark.parametrize("failure", ["media", "cancel"])
def test_native_q_discovery_failure_never_returns_staged_geometry(
    factory: type[LinuxQ | WindowsQ | MacOSQ], failure: str
) -> None:
    native = factory()
    token = CancellationToken()
    drive = HardwareService(native.backend).load(native.devices[0].identifier, token)
    native.after_read = native.change_media if failure == "media" else token.cancel
    exception = JobCancelled if failure == "cancel" else DeviceError
    with pytest.raises(exception) as caught:
        discover_drive_layout(drive, token)
    if isinstance(caught.value, DeviceError):
        assert caught.value.code == DeviceErrorCode.MEDIA_CHANGED
    assert not drive.layout.gaps_known
    assert all(reader._closed for reader in native.opened)
