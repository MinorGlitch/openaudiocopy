"""Exercise Darwin ABI buffers without opening an actual device."""

import ctypes
import errno
import plistlib
from dataclasses import replace
from types import SimpleNamespace

import pytest
from support.scripted_drive import full_toc, msf

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode
from openaudiocopy.core.models.recovery import SecureSettings
from openaudiocopy.core.models.units import SectorAddress, SectorCount
from openaudiocopy.devices.hardware import HardwareService
from openaudiocopy.devices.hardware.capabilities import CacheMethod, CacheRule
from openaudiocopy.devices.hardware.macos.backend import MacOSBackend
from openaudiocopy.devices.hardware.macos.ioctl import (
    READ_CD,
    READ_TOC,
    NativeCd,
    ReadRequest,
    TocRequest,
    device_error,
)
from openaudiocopy.devices.hardware.macos.registry import RegistryDrive, parse_registry


def test_darwin_requests_use_correct_buffers_counts_and_byte_offsets() -> None:
    toc = full_toc()
    pcm = b"\x01\x80\xfe\x7f" * (588 * 2)

    def ioctl(fd: int, command: int, payload: bytearray) -> None:
        assert fd == 42
        if command == READ_TOC:
            request = TocRequest.from_buffer(payload)
            assert request.format == 2 and request.as_time == 1 and request.session == 0
            assert not any(request.reserved_first) and not any(request.reserved_second)
            ctypes.memmove(request.buffer, toc, len(toc))
            request.buffer_length = len(toc)
        else:
            assert command == READ_CD
            request = ReadRequest.from_buffer(payload)
            assert request.offset == 123 * 2352
            assert request.sector_type == 1 and request.sector_area == 0x10
            assert request.buffer_length == len(pcm)
            assert not any(request.reserved)
            ctypes.memmove(request.buffer, pcm, len(pcm))

    native = NativeCd(42, ioctl)
    assert native.toc(CancellationToken()) == toc
    assert native.audio(SectorAddress(123), SectorCount(2), CancellationToken()) == pcm


@pytest.mark.parametrize("returned", [2351, 2353])
def test_native_transfer_uses_actual_returned_length(returned: int) -> None:
    def ioctl(_fd: int, _command: int, payload: bytearray) -> None:
        ReadRequest.from_buffer(payload).buffer_length = returned

    native = NativeCd(42, ioctl)
    with pytest.raises(DeviceError) as caught:
        native.audio(SectorAddress(0), SectorCount(1), CancellationToken())
    expected = DeviceErrorCode.READ_FAILED
    if returned > 2352:
        expected = DeviceErrorCode.INVALID_RESPONSE
    assert caught.value.code == expected


def test_native_cancellation_after_call_discards_result() -> None:
    token = CancellationToken()

    def ioctl(_fd: int, _command: int, _payload: bytearray) -> None:
        token.cancel()

    with pytest.raises(JobCancelled):
        NativeCd(42, ioctl).audio(SectorAddress(0), SectorCount(1), token)


@pytest.mark.parametrize("c2", [False, True])
@pytest.mark.parametrize("count", [1, 2])
def test_darwin_sector_address_survives_area_selection_through_session(
    monkeypatch: pytest.MonkeyPatch, c2: bool, count: int
) -> None:
    toc = bytearray(full_toc())
    toc[34:37] = msf(1200)
    closed: list[int] = []
    monkeypatch.setattr(
        "openaudiocopy.devices.hardware.macos.ioctl.os",
        SimpleNamespace(close=closed.append),
    )

    def ioctl(_fd: int, command: int, payload: bytearray) -> None:
        if command == READ_TOC:
            toc_request = TocRequest.from_buffer(payload)
            ctypes.memmove(toc_request.buffer, bytes(toc), len(toc))
            toc_request.buffer_length = len(toc)
            return
        request = ReadRequest.from_buffer(payload)
        # Emulate Apple's addressing rules, independently of the caller's LBA.
        stride = 2646 if request.sector_area == 0x12 else 2352
        first = request.offset // stride
        sectors = request.buffer_length // stride
        data = b"".join(
            sector.to_bytes(4, "little") * 588
            + (b"\x80" + bytes(292) + b"\x01" if stride == 2646 else b"")
            for sector in range(first, first + sectors)
        )
        ctypes.memmove(request.buffer, data, len(data))

    registry = (RegistryDrive("macos:90", "Reader", "disk7", "200", "1.0"),)
    backend = MacOSBackend(
        lambda _token: registry, lambda _path: NativeCd(42, ioctl), direct_opener=None
    )
    token = CancellationToken()
    loaded = HardwareService(backend).load("macos:90", token)
    configured = loaded.with_read_features(
        CacheRule(CacheMethod.UNCACHED), SecureSettings(bypass_cache=False, use_c2=c2)
    )
    expected = b"".join(
        sector.to_bytes(4, "little") * 588 for sector in range(900, 900 + count)
    )
    for context in (loaded.inspect(token), configured.open(configured.layout.media_id)):
        with context as session:
            block = session.read(SectorAddress(900), SectorCount(count), token, c2=c2)
            assert block.start == 900 and block.pcm == expected
            if c2:
                assert block.c2_masks == (b"\x08" + bytes(586) + b"\x01") * count
            else:
                assert block.c2_masks is None
    assert closed == [42, 42, 42]


@pytest.mark.parametrize(
    ("number", "code"),
    [
        (errno.EACCES, DeviceErrorCode.PERMISSION_DENIED),
        (errno.ENXIO, DeviceErrorCode.NO_MEDIA),
        (errno.ENODEV, DeviceErrorCode.DISCONNECTED),
        (errno.EBUSY, DeviceErrorCode.BUSY),
        (errno.ETIMEDOUT, DeviceErrorCode.TIMEOUT),
        (errno.EIO, DeviceErrorCode.READ_FAILED),
        (errno.ENOTTY, DeviceErrorCode.UNSUPPORTED),
    ],
)
def test_native_errors_remain_actionable(number: int, code: DeviceErrorCode) -> None:
    assert device_error(OSError(number, "fixture")).code == code


def registry_data(bsd_name: str = "disk7") -> bytes:
    return plistlib.dumps(
        [
            {
                "IORegistryEntryID": 90,
                "Device Characteristics": {
                    "Vendor Name": " Vendor ",
                    "Product Name": "Reader",
                },
                "IORegistryEntryChildren": [
                    {
                        "IOObjectClass": "IOCDMedia",
                        "Whole": True,
                        "IORegistryEntryID": 200,
                        "BSD Name": bsd_name,
                    }
                ],
            },
            {"IORegistryEntryID": 91},
        ]
    )


def test_registry_reads_how_the_drive_is_connected() -> None:
    (node,) = plistlib.loads(registry_data())[:1]
    node["Protocol Characteristics"] = {"Physical Interconnect": " USB "}

    (drive,) = parse_registry(plistlib.dumps([node]))

    assert drive.connection == "USB"
    # A drive that does not say is still listed.
    assert parse_registry(registry_data())[0].connection == ""


def test_registry_keeps_empty_drives_and_generation_separate_from_path() -> None:
    loaded, empty = parse_registry(registry_data())
    assert loaded == RegistryDrive("macos:90", "Vendor Reader", "disk7", "200")
    assert empty.bsd_name is None and empty.generation is None
    assert parse_registry(b"") == parse_registry(plistlib.dumps([])) == ()


@pytest.mark.parametrize(
    "payload",
    [
        b"not a plist",
        b'<?xml version="1.0"?><plist><array>',
        plistlib.dumps({}),
        registry_data("disk7s1"),
        registry_data("../../tmp/file"),
    ],
)
def test_malformed_registry_cannot_select_arbitrary_paths(payload: bytes) -> None:
    with pytest.raises(DeviceError) as caught:
        parse_registry(payload)
    assert caught.value.code == DeviceErrorCode.INVALID_RESPONSE


def test_macos_backend_rechecks_media_and_does_not_claim_freshness(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    drives = [RegistryDrive("macos:90", "Reader", "disk7", "200")]
    opened = []
    closed = []
    monkeypatch.setattr(
        "openaudiocopy.devices.hardware.macos.ioctl.os",
        SimpleNamespace(close=closed.append),
    )

    def ioctl(_fd: int, command: int, payload: bytearray) -> None:
        if command == READ_TOC:
            request = TocRequest.from_buffer(payload)
            toc = full_toc()
            ctypes.memmove(request.buffer, toc, len(toc))
            request.buffer_length = len(toc)

    def opener(path: str) -> NativeCd:
        opened.append(path)
        return NativeCd(42, ioctl)

    backend = MacOSBackend(lambda _token: tuple(drives), opener, direct_opener=None)
    token = CancellationToken()
    info = backend.discover(token)[0].info
    assert (
        not info.supports_fresh_reads
        and not info.supports_c2
        and not info.supports_cache_bypass
    )
    drive = HardwareService(backend).load(info.identifier, token)
    with drive.open(drive.layout.media_id) as session:
        block = session.read(SectorAddress(0), SectorCount(1), token)
        assert not block.fresh and block.acquisition_id is None
        drives[0] = replace(drives[0], generation="201")
        with pytest.raises(DeviceError) as caught:
            session.read(SectorAddress(0), SectorCount(1), token)
        assert caught.value.code == DeviceErrorCode.MEDIA_CHANGED

    assert opened == ["/dev/rdisk7", "/dev/rdisk7"]
    assert closed == [42, 42]
