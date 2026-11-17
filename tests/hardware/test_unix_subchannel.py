"""Validate addressed P-W transfers at the Linux and Darwin native boundaries."""

import ctypes
import errno
import mmap
from collections.abc import Callable

import pytest

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode
from openaudiocopy.core.models.units import SectorAddress, SectorCount
from openaudiocopy.devices.hardware.linux.native import SG_IO, SgRequest
from openaudiocopy.devices.hardware.linux.native import NativeCd as LinuxCd
from openaudiocopy.devices.hardware.macos.backend import MacOSConnection
from openaudiocopy.devices.hardware.macos.ioctl import READ_CD, ReadRequest
from openaudiocopy.devices.hardware.macos.ioctl import NativeCd as MacOSCd
from openaudiocopy.devices.hardware.macos.registry import RegistryDrive


def _raw_blocks(start: int, count: int) -> bytes:
    # Arbitrary raw channel bits, including values that must not be BCD-converted.
    return b"".join(
        sector.to_bytes(4, "big") + bytes(range(92))
        for sector in range(start, start + count)
    )


def _sectors_with_subchannels(start: int, count: int) -> bytes:
    return b"".join(
        b"\xff" * 2352 + _raw_blocks(sector, 1)
        for sector in range(start, start + count)
    )


def test_linux_reads_only_raw_pw_and_splits_at_the_adapter_byte_limit() -> None:
    requests: list[tuple[int, int]] = []

    def ioctl(fd: int, code: int, payload: int | bytearray) -> int:
        assert fd == 42 and code == SG_IO and isinstance(payload, bytearray)
        request = SgRequest.from_buffer(payload)
        command = ctypes.string_at(request.command, request.command_length)
        assert command[0:2] == b"\xbe\x00"
        assert command[9:] == b"\x00\x01\x00"
        assert len(command) == 12
        assert request.direction == -3 and request.interface_id == ord("S")
        assert request.data is not None and request.data % mmap.PAGESIZE == 0
        assert request.data_length <= 2352
        start = int.from_bytes(command[2:6], "big")
        count = int.from_bytes(command[6:9], "big")
        requests.append((start, count))
        raw = _raw_blocks(start, count)
        assert request.data_length == len(raw)
        ctypes.memmove(request.data, raw, len(raw))
        return 0

    native = LinuxCd(42, ioctl, max_transfer_bytes=2352)
    result = native.subchannel(SectorAddress(900), SectorCount(64), CancellationToken())
    assert requests == [(900, 24), (924, 24), (948, 16)]
    assert result == _raw_blocks(900, 64)


def test_macos_uses_selected_subchannel_stride_and_preserves_raw_bytes() -> None:
    def ioctl(fd: int, code: int, payload: bytearray) -> None:
        assert fd == 42 and code == READ_CD
        request = ReadRequest.from_buffer(payload)
        assert request.sector_area == 0xF9 and request.sector_type == 0
        assert not any(request.reserved)
        assert request.offset % 2448 == 0 and request.buffer_length % 2448 == 0
        # Emulate IOCDMedia's selected-area addressing independently of input LBA.
        start, count = request.offset // 2448, request.buffer_length // 2448
        assert start == 900 and count == 64
        raw = _sectors_with_subchannels(start, count)
        ctypes.memmove(request.buffer, raw, len(raw))

    native = MacOSCd(42, ioctl)
    result = native.subchannel(SectorAddress(900), SectorCount(64), CancellationToken())
    assert result == _raw_blocks(900, 64)


def _native(
    platform: str,
    action: Callable[[SgRequest | ReadRequest], None],
) -> LinuxCd | MacOSCd:
    if platform == "linux":

        def linux_ioctl(_fd: int, _code: int, payload: int | bytearray) -> int:
            assert isinstance(payload, bytearray)
            action(SgRequest.from_buffer(payload))
            return 0

        return LinuxCd(42, linux_ioctl, max_transfer_bytes=2352)

    def macos_ioctl(_fd: int, _code: int, payload: bytearray) -> None:
        action(ReadRequest.from_buffer(payload))

    return MacOSCd(42, macos_ioctl)


@pytest.mark.parametrize("platform", ["linux", "macos"])
@pytest.mark.parametrize("length_delta", [None, -1, 1])
def test_subchannel_rejects_partial_and_oversized_transfers(
    platform: str, length_delta: int | None
) -> None:
    def respond(request: SgRequest | ReadRequest) -> None:
        if isinstance(request, SgRequest):
            request.residual = (
                request.data_length if length_delta is None else -length_delta
            )
        else:
            request.buffer_length = (
                0 if length_delta is None else request.buffer_length + length_delta
            )

    with pytest.raises(DeviceError) as caught:
        _native(platform, respond).subchannel(
            SectorAddress(0), SectorCount(1), CancellationToken()
        )
    assert caught.value.code == DeviceErrorCode.INVALID_RESPONSE


@pytest.mark.parametrize("platform", ["linux", "macos"])
@pytest.mark.parametrize(
    ("start", "count"),
    [(-151, 1), (0, 0), (0, 65), (0x100000000, 1), (0xFFFFFFFF, 2)],
)
def test_invalid_native_subchannel_ranges_never_issue_io(
    platform: str, start: int, count: int
) -> None:
    def unexpected(_request: SgRequest | ReadRequest) -> None:
        pytest.fail("Invalid subchannel range reached native I/O")

    with pytest.raises(DeviceError) as caught:
        _native(platform, unexpected).subchannel(
            SectorAddress(start), SectorCount(count), CancellationToken()
        )
    assert caught.value.code == DeviceErrorCode.OUT_OF_RANGE


@pytest.mark.parametrize("platform", ["linux", "macos"])
def test_final_lba_does_not_overflow_native_address(platform: str) -> None:
    def respond(request: SgRequest | ReadRequest) -> None:
        if isinstance(request, SgRequest):
            command = ctypes.string_at(request.command, request.command_length)
            assert command[2:9] == b"\xff\xff\xff\xff\x00\x00\x01"
            buffer = request.data
        else:
            assert request.offset == 0xFFFFFFFF * 2448
            buffer = request.buffer
        data = bytes(range(96))
        if platform == "macos":
            data = bytes(2352) + data
        ctypes.memmove(buffer, data, len(data))

    result = _native(platform, respond).subchannel(
        SectorAddress(0xFFFFFFFF), SectorCount(1), CancellationToken()
    )
    assert result == bytes(range(96))


@pytest.mark.parametrize("platform", ["linux", "macos"])
@pytest.mark.parametrize("cancel_before", [False, True])
def test_subchannel_cancellation_discards_results_and_stops_split_reads(
    platform: str, cancel_before: bool
) -> None:
    token = CancellationToken()
    calls = 0

    def respond(_request: SgRequest | ReadRequest) -> None:
        nonlocal calls
        calls += 1
        token.cancel()

    if cancel_before:
        token.cancel()
    with pytest.raises(JobCancelled):
        _native(platform, respond).subchannel(
            SectorAddress(900), SectorCount(64), token
        )
    assert calls == (0 if cancel_before else 1)


@pytest.mark.parametrize("platform", ["linux", "macos"])
def test_unsupported_raw_subchannels_are_explicit(platform: str) -> None:
    def respond(request: SgRequest | ReadRequest) -> None:
        if isinstance(request, SgRequest):
            request.status = 2
            request.sense_length = 4
            ctypes.memmove(request.sense, b"\x72\x05\x24\x00", 4)
        else:
            raise OSError(errno.ENOTSUP, "Unsupported sector areas")

    with pytest.raises(DeviceError) as caught:
        _native(platform, respond).subchannel(
            SectorAddress(900), SectorCount(1), CancellationToken()
        )
    assert caught.value.code == DeviceErrorCode.UNSUPPORTED


def test_macos_connection_forwards_subchannel_data() -> None:
    def ioctl(_fd: int, _code: int, payload: bytearray) -> None:
        request = ReadRequest.from_buffer(payload)
        assert request.offset == 900 * 2448 and request.buffer_length == 2 * 2448
        raw = _sectors_with_subchannels(900, 2)
        ctypes.memmove(request.buffer, raw, len(raw))

    drive = RegistryDrive("macos:90", "Reader", "disk7", "200")
    connection = MacOSConnection(drive, MacOSCd(42, ioctl), lambda _cancel: (drive,))
    assert connection.read_subchannel(
        SectorAddress(900), SectorCount(2), CancellationToken()
    ) == _raw_blocks(900, 2)
