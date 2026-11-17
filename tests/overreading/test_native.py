"""Exercise addresses, exact transfers and media lifetime below native adapters."""

import ctypes

import pytest
from hardware.native_fakes import LinuxHarness, WindowsHarness

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode
from openaudiocopy.core.models.units import SectorAddress, SectorCount
from openaudiocopy.devices.hardware import HardwareService
from openaudiocopy.devices.hardware.linux.native import SG_IO, SgRequest
from openaudiocopy.devices.hardware.macos.ioctl import READ_CD, ReadRequest
from openaudiocopy.devices.hardware.macos.ioctl import NativeCd as MacCd
from openaudiocopy.devices.hardware.session import HardwareSession
from openaudiocopy.devices.hardware.windows.scsi import (
    SCSI_PASS_THROUGH,
    ScsiPassThrough,
)


def audio_payload(start: int, count: int, c2: bool) -> bytes:
    return b"".join(
        (
            (sector & 0xFFFFFFFF).to_bytes(4, "little") * 588
            + (b"\x80" + bytes(293) if c2 else b"")
        )
        for sector in range(start, start + count)
    )


class LinuxEdges(LinuxHarness):
    def __init__(self) -> None:
        super().__init__()
        self.short = False

    def ioctl(self, fd: int, code: int, argument: int | bytearray) -> int:
        if code == SG_IO and isinstance(argument, bytearray):
            request = SgRequest.from_buffer(argument)
            command = ctypes.string_at(request.command, request.command_length)
            if command[0] == 0xBE:
                self.commands.append(command)
                start = int.from_bytes(command[2:6], "big", signed=True)
                count = int.from_bytes(command[6:9], "big")
                data = audio_payload(start, count, command[9] == 0x12)
                assert request.data_length == len(data)
                ctypes.memmove(request.data, data, len(data))
                request.residual = int(self.short)
                self.after_read()
                return 0
        return super().ioctl(fd, code, argument)


class WindowsEdges(WindowsHarness):
    def __init__(self) -> None:
        super().__init__()
        self.commands: list[bytes] = []
        self.short = False
        # Large enough adapter limit to test the small buffered-command bound.
        self.descriptor = b"".join(
            v.to_bytes(4, "little") for v in (32, 32, 262144, 64, 7, 0, 0, 0)
        )
        self.command_opens = 0

    def open_commands(self, path: str) -> int:
        assert path == self.devices[0].path
        self.command_opens += 1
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
            return super().control(
                handle, command, payload, capacity, alignment=alignment
            )
        assert handle == 43
        response = bytearray(payload)
        request = ScsiPassThrough.from_buffer(response)
        cdb = bytes(request.command[: request.command_length])
        self.commands.append(cdb)
        start = int.from_bytes(cdb[2:6], "big", signed=True)
        count = int.from_bytes(cdb[6:9], "big")
        audio = audio_payload(start, count, cdb[9] == 0x12)
        assert request.data_length == len(audio) <= 16384
        assert request.data_offset % alignment == 0
        assert request.direction == 1
        response[request.data_offset : request.data_offset + len(audio)] = audio
        request.sense_length = 0
        request.data_length -= int(self.short)
        self.after_read()
        return bytes(response)


@pytest.mark.parametrize("factory", [LinuxEdges, WindowsEdges])
@pytest.mark.parametrize("c2", [False, True])
@pytest.mark.parametrize("start,count", [(-2, 4), (8, 4), (-75, 64)])
def test_native_commands_preserve_signed_addresses(
    factory: type[LinuxEdges] | type[WindowsEdges], start: int, count: int, c2: bool
) -> None:
    fixture = factory()
    if isinstance(fixture, LinuxEdges):
        reader = fixture.open(fixture.devices[0])
    else:
        reader = fixture.open(fixture.devices[0])
    assert reader.edge_audio(
        SectorAddress(start), SectorCount(count), CancellationToken(), c2=c2
    ) == audio_payload(start, count, c2)
    audio_commands = [c for c in fixture.commands if c[0] == 0xBE]
    assert all(c[1] == 4 and c[9] == (0x12 if c2 else 0x10) for c in audio_commands)
    if start == -2:
        assert int.from_bytes(audio_commands[0][2:6], "big") == 0xFFFFFFFE
        assert int.from_bytes(audio_commands[0][6:9], "big") == 2
        assert int.from_bytes(audio_commands[1][2:6], "big") == 0
    if isinstance(fixture, WindowsEdges):
        assert all(int.from_bytes(c[6:9], "big") <= 6 for c in audio_commands)
    reader.close()


@pytest.mark.parametrize("factory", [LinuxEdges, WindowsEdges])
def test_edge_reads_use_hardware_media_checks(
    factory: type[LinuxEdges] | type[WindowsEdges],
) -> None:
    fixture = factory()
    token = CancellationToken()
    drive = HardwareService(fixture.backend).load(fixture.devices[0].identifier, token)
    with drive.open(drive.layout.media_id) as session:
        assert isinstance(session, HardwareSession)
        block = session.read_edge(SectorAddress(-1), SectorCount(1), token)
        assert block.pcm == audio_payload(-1, 1, False)
        assert not block.fresh and block.acquisition_id is None
        fixture.after_read = fixture.change_media
        with pytest.raises(DeviceError) as caught:
            session.read_edge(SectorAddress(8), SectorCount(1), token)
        assert caught.value.code == DeviceErrorCode.MEDIA_CHANGED


@pytest.mark.parametrize("factory", [LinuxEdges, WindowsEdges])
def test_underrun_is_not_audio(factory: type[LinuxEdges] | type[WindowsEdges]) -> None:
    fixture = factory()
    fixture.short = True
    if isinstance(fixture, LinuxEdges):
        reader = fixture.open(fixture.devices[0])
    else:
        reader = fixture.open(fixture.devices[0])
    with pytest.raises(DeviceError) as caught:
        reader.edge_audio(SectorAddress(-1), SectorCount(1), CancellationToken())
    assert caught.value.code == DeviceErrorCode.READ_FAILED
    reader.close()


@pytest.mark.parametrize("c2", [False, True])
def test_apple_wraps_lba_before_multiplying_by_selected_stride(c2: bool) -> None:
    seen = []

    def ioctl(_fd: int, code: int, data: bytearray) -> None:
        assert code == READ_CD
        request = ReadRequest.from_buffer(data)
        stride = 2646 if c2 else 2352
        assert request.offset % stride == 0
        raw_lba = request.offset // stride
        start = raw_lba if raw_lba < 0x80000000 else raw_lba - 0x100000000
        count = request.buffer_length // stride
        seen.append((start, count))
        assert request.sector_type == 1 and request.sector_area == (
            0x12 if c2 else 0x10
        )
        audio = audio_payload(start, count, c2)
        ctypes.memmove(request.buffer, audio, len(audio))

    reader = MacCd(42, ioctl)
    assert reader.edge_audio(
        SectorAddress(-2), SectorCount(4), CancellationToken(), c2=c2
    ) == audio_payload(-2, 4, c2)
    assert seen == [(-2, 2), (0, 2)]


@pytest.mark.parametrize("factory", [LinuxEdges, WindowsEdges])
def test_cancellation_drops_native_edge_audio(
    factory: type[LinuxEdges] | type[WindowsEdges],
) -> None:
    fixture = factory()
    token = CancellationToken()
    fixture.after_read = token.cancel
    if isinstance(fixture, LinuxEdges):
        reader = fixture.open(fixture.devices[0])
    else:
        reader = fixture.open(fixture.devices[0])
    with pytest.raises(JobCancelled):
        reader.edge_audio(SectorAddress(-1), SectorCount(1), token)
    reader.close()
