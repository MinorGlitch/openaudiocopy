"""Windows media lifetime and raw-read requirements, independent of physical media."""

import mmap
from dataclasses import replace

import pytest
from support.native_harness import WindowsHarness

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode
from openaudiocopy.core.models.units import SectorAddress, SectorCount
from openaudiocopy.devices.hardware import HardwareService
from openaudiocopy.devices.hardware.scsi_sense import UnrecoveredReadError
from openaudiocopy.devices.hardware.windows.abi import CHECK_VERIFY
from openaudiocopy.devices.hardware.windows.discovery import wide_string
from openaudiocopy.devices.hardware.windows.errors import device_error


def test_windows_raw_read_uses_cooked_offsets_and_adapter_limits() -> None:
    fixture = WindowsHarness()
    reader = fixture.open(fixture.devices[0])
    result = reader.audio(SectorAddress(1), SectorCount(5), CancellationToken())
    assert result == fixture.raw[2352 : 6 * 2352]
    assert [
        (request.disk_offset, request.sector_count) for request in fixture.requests
    ] == [
        (2048, 2),
        (6144, 2),
        (10240, 1),
    ]


@pytest.mark.parametrize(
    ("maximum", "pages", "expected"),
    [(2352, 128, 1), (65536, 1, min(8, mmap.PAGESIZE // 2352)), (150528, 128, 8)],
)
def test_windows_respects_byte_and_page_transfer_limits(
    maximum: int, pages: int, expected: int
) -> None:
    fixture = WindowsHarness()
    data = bytearray(fixture.descriptor)
    data[8:12] = maximum.to_bytes(4, "little")
    data[12:16] = pages.to_bytes(4, "little")
    fixture.descriptor = bytes(data)
    reader = fixture.open(fixture.devices[0])
    assert (
        reader.audio(SectorAddress(0), SectorCount(8), CancellationToken())
        == fixture.raw
    )
    assert max(request.sector_count for request in fixture.requests) == expected


@pytest.mark.parametrize(
    "change", ["counter", "arrival", "missing-arrival", "disconnect"]
)
def test_windows_same_toc_replacement_invalidates_loaded_media(change: str) -> None:
    fixture = WindowsHarness()
    token = CancellationToken()
    drive = HardwareService(fixture.backend).load(fixture.devices[0].identifier, token)
    with drive.open(drive.layout.media_id) as session:
        if change == "counter":
            fixture.counter += 1
        elif change == "arrival":
            fixture.devices[0] = replace(fixture.devices[0], arrival=9001)
            fixture.counter = 0  # A restarted driver can reset its change count.
        elif change == "missing-arrival":
            fixture.devices[0] = replace(fixture.devices[0], arrival=None)
        else:
            fixture.devices.clear()
        with pytest.raises(DeviceError):
            session.read(SectorAddress(0), SectorCount(1), token)
    assert len(fixture.closed) == len(fixture.opened)
    assert fixture.requests == []


def test_windows_missing_media_count_is_not_a_zero_generation() -> None:
    class MissingCount(WindowsHarness):
        def control(
            self,
            handle: int,
            command: int,
            payload: bytes,
            capacity: int,
            *,
            alignment: int = 1,
        ) -> bytes:
            if command == CHECK_VERIFY:
                return b""
            return super().control(
                handle, command, payload, capacity, alignment=alignment
            )

    fixture = MissingCount()
    with pytest.raises(DeviceError) as caught:
        fixture.open(fixture.devices[0]).generation(CancellationToken())
    assert caught.value.code == DeviceErrorCode.INVALID_RESPONSE


@pytest.mark.parametrize(
    ("number", "expected"),
    [
        (5, DeviceErrorCode.PERMISSION_DENIED),
        (32, DeviceErrorCode.BUSY),
        (21, DeviceErrorCode.NO_MEDIA),
        (1112, DeviceErrorCode.NO_MEDIA),
        (1110, DeviceErrorCode.MEDIA_CHANGED),
        (1111, DeviceErrorCode.MEDIA_CHANGED),
        (1167, DeviceErrorCode.DISCONNECTED),
        (121, DeviceErrorCode.TIMEOUT),
        (50, DeviceErrorCode.UNSUPPORTED),
        # The CD-ROM class driver's errors for an illegal request, an address
        # out of range and a hardware error.
        (1, DeviceErrorCode.UNSUPPORTED),
        (27, DeviceErrorCode.UNSUPPORTED),
        (1117, DeviceErrorCode.READ_FAILED),
    ],
)
def test_win32_failures_have_actionable_codes(
    number: int, expected: DeviceErrorCode
) -> None:
    assert device_error(number, "fixture").code == expected


def test_a_medium_error_is_an_unrecovered_read() -> None:
    error = device_error(23, "fixture")

    assert isinstance(error, UnrecoveredReadError)
    assert error.code == DeviceErrorCode.READ_FAILED


@pytest.mark.parametrize("data", [b"x", b"x\0", b"\0\xd8\0\0"])
def test_device_strings_reject_truncation_and_invalid_utf16(data: bytes) -> None:
    with pytest.raises(DeviceError):
        wide_string(data)


def test_windows_utf16_paths_do_not_depend_on_host_wchar_size() -> None:
    assert wide_string("\\\\?\\Оптично 🟢\0".encode("utf-16-le")) == "\\\\?\\Оптично 🟢"


def test_windows_identity_uses_product_revision_and_actual_descriptor_bounds() -> None:
    fixture = WindowsHarness()
    reader = fixture.open(fixture.devices[0])
    identity = reader.identity(CancellationToken())
    assert identity is not None
    assert identity.model == "Fixture Reader" and identity.firmware == "1.0"
    assert identity.transport == "windows-cdrom-raw-v1"
    assert identity.connection == "bus-7"
    data = bytearray(fixture.identity_descriptor)
    data[20:24] = (len(data) + 1).to_bytes(4, "little")
    fixture.identity_descriptor = bytes(data)
    with pytest.raises(DeviceError) as caught:
        fixture.backend.connect(fixture.devices[0].identifier, CancellationToken())
    assert caught.value.code == DeviceErrorCode.INVALID_RESPONSE
    assert fixture.closed == [42]


def test_missing_windows_firmware_does_not_block_sequential_reading() -> None:
    fixture = WindowsHarness()
    data = bytearray(fixture.identity_descriptor)
    data[20:24] = bytes(4)
    fixture.identity_descriptor = bytes(data)
    drive = HardwareService(fixture.backend).load(
        fixture.devices[0].identifier, CancellationToken()
    )
    assert drive.identity is None and not drive.info.supports_fresh_reads
