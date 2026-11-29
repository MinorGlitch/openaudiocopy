"""Linux ABI responses, SCSI failure semantics and sysfs discovery."""

import ctypes
from pathlib import Path

import pytest

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode
from openaudiocopy.core.models.units import SectorAddress, SectorCount
from openaudiocopy.devices.hardware.linux.discovery import discover_devices
from openaudiocopy.devices.hardware.linux.native import (
    SG_IO,
    NativeCd,
    SgRequest,
    device_error,
)

from .native_fakes import LinuxHarness


@pytest.mark.parametrize(
    ("status", "sense", "expected"),
    [
        (2, bytes.fromhex("72 02 3a 00"), DeviceErrorCode.NO_MEDIA),
        (2, bytes.fromhex("72 06 28 00"), DeviceErrorCode.MEDIA_CHANGED),
        (2, bytes.fromhex("72 05 20 00"), DeviceErrorCode.UNSUPPORTED),
        (
            2,
            bytes.fromhex("70 00 02 00 00 00 00 06 00 00 00 00 3a 00"),
            DeviceErrorCode.NO_MEDIA,
        ),
        (8, b"", DeviceErrorCode.READ_FAILED),
    ],
)
def test_scsi_status_is_checked_even_when_ioctl_succeeds(
    status: int, sense: bytes, expected: DeviceErrorCode
) -> None:
    def ioctl(_fd: int, code: int, payload: int | bytearray) -> int:
        assert code == SG_IO and isinstance(payload, bytearray)
        request = SgRequest.from_buffer(payload)
        request.status = status
        request.sense_length = len(sense)
        ctypes.memmove(request.sense, sense, len(sense))
        return 0

    with pytest.raises(DeviceError) as caught:
        NativeCd(42, ioctl, max_transfer_bytes=64 * 2352).audio(
            SectorAddress(0), SectorCount(1), CancellationToken()
        )
    assert caught.value.code == expected


@pytest.mark.parametrize(
    ("field", "value", "expected"),
    [
        ("host_status", 3, DeviceErrorCode.TIMEOUT),
        ("host_status", 7, DeviceErrorCode.READ_FAILED),
        ("driver_status", 8, DeviceErrorCode.READ_FAILED),
        ("info", 1, DeviceErrorCode.READ_FAILED),
        ("residual", -1, DeviceErrorCode.INVALID_RESPONSE),
        ("residual", 2353, DeviceErrorCode.INVALID_RESPONSE),
        ("sense_length", 65, DeviceErrorCode.INVALID_RESPONSE),
    ],
)
def test_transport_and_length_failures_are_not_audio(
    field: str, value: int, expected: DeviceErrorCode
) -> None:
    def ioctl(_fd: int, _code: int, payload: int | bytearray) -> int:
        assert isinstance(payload, bytearray)
        setattr(SgRequest.from_buffer(payload), field, value)
        return 0

    with pytest.raises(DeviceError) as caught:
        NativeCd(42, ioctl, max_transfer_bytes=64 * 2352).audio(
            SectorAddress(0), SectorCount(1), CancellationToken()
        )
    assert caught.value.code == expected


@pytest.mark.parametrize(
    ("number", "expected"),
    [
        (13, DeviceErrorCode.PERMISSION_DENIED),
        (123, DeviceErrorCode.NO_MEDIA),
        (19, DeviceErrorCode.DISCONNECTED),
        (110, DeviceErrorCode.TIMEOUT),
        (38, DeviceErrorCode.UNSUPPORTED),
        (95, DeviceErrorCode.UNSUPPORTED),
    ],
)
def test_linux_errno_numbers_are_independent_of_test_host(
    number: int, expected: DeviceErrorCode
) -> None:
    assert device_error(OSError(number, "fixture")).code == expected


def test_sysfs_only_lists_whole_optical_devices(tmp_path: Path) -> None:
    for name, kind in (("sr0", "5"), ("sr1", "5"), ("sda", "0")):
        entry = tmp_path / name
        (entry / "device").mkdir(parents=True)
        for field, value in (("type", kind), ("vendor", "Vendor"), ("model", "Reader")):
            (entry / "device" / field).write_text(value)
        (entry / "dev").write_text("11:0")
    (tmp_path / "sr1" / "partition").write_text("1")
    result = discover_devices(CancellationToken(), tmp_path, Path("/fixture-dev"))
    assert len(result) == 1
    assert result[0].name == "Vendor Reader"
    assert result[0].path == str(Path("/fixture-dev") / "sr0")
    assert result[0].identifier == f"linux:{(tmp_path / 'sr0').resolve()}"


def test_media_generation_detects_reinsertion_and_device_recreation() -> None:
    fixture = LinuxHarness()
    reader = fixture.open(fixture.devices[0])
    token = CancellationToken()
    before = reader.generation(token)
    fixture.timestamp += 1
    assert reader.generation(token) != before
    fixture.timestamp -= 1
    fixture.sequence += 1
    assert reader.generation(token) != before
    reader.close()
    reader.close()
    assert fixture.closed == [42]
    with pytest.raises(DeviceError) as caught:
        reader.toc(token)
    assert caught.value.code == DeviceErrorCode.CLOSED


def test_one_inaccessible_device_does_not_hide_other_drives() -> None:
    fixture = LinuxHarness()
    original = fixture.open

    def denied(_device: object) -> NativeCd:
        raise DeviceError(DeviceErrorCode.PERMISSION_DENIED, "No access")

    fixture.backend._opener = denied
    (listing,) = fixture.backend.discover(CancellationToken())
    assert not listing.media_present and listing.unavailable_reason == "No access"
    fixture.backend._opener = original
    assert fixture.backend.discover(CancellationToken())[0].media_present


@pytest.mark.parametrize(
    ("hardware_kib", "segments", "segment_size", "expected"),
    [(120, 128, 65536, 120 * 1024), (32, 128, 65536, 32 * 1024), (120, 1, 4096, 4096)],
)
def test_linux_transfer_limits_come_from_the_block_queue(
    tmp_path: Path, hardware_kib: int, segments: int, segment_size: int, expected: int
) -> None:
    from openaudiocopy.devices.hardware.linux.limits import transfer_limit

    queue = tmp_path / "queue"
    queue.mkdir()
    for field, value in (
        ("max_hw_sectors_kb", hardware_kib),
        ("max_segments", segments),
        ("max_segment_size", segment_size),
    ):
        (queue / field).write_text(str(value))
    assert transfer_limit(tmp_path) == expected


def test_unavailable_queue_limits_are_reported_instead_of_guessed(
    tmp_path: Path,
) -> None:
    from openaudiocopy.devices.hardware.linux.limits import transfer_limit

    with pytest.raises(DeviceError) as caught:
        transfer_limit(tmp_path)
    assert caught.value.code == DeviceErrorCode.UNSUPPORTED


def test_segment_limit_does_not_merge_discontinuous_page_tails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from openaudiocopy.devices.hardware.linux import limits

    monkeypatch.setattr(limits.mmap, "PAGESIZE", 4096)
    queue = tmp_path / "queue"
    queue.mkdir()
    for field, value in (
        ("max_hw_sectors_kb", 120),
        ("max_segments", 2),
        ("max_segment_size", 3000),
    ):
        (queue / field).write_text(str(value))
    # A 4096-byte page needs two segments; the following page needs a third.
    assert limits.transfer_limit(tmp_path) == 4096


@pytest.mark.parametrize(("rate", "multiplier"), [(None, 0), (1765, 10), (1, 1)])
def test_read_only_speed_selection_uses_cdrom_ioctl_when_sg_io_is_denied(
    rate: int | None, multiplier: int
) -> None:
    calls = []

    def ioctl(_fd: int, command: int, payload: int | bytearray) -> int:
        calls.append(command)
        if command == SG_IO:
            raise PermissionError(1, "SG_IO opcode denied")
        assert command == 0x5322 and payload == multiplier
        return 0

    NativeCd(42, ioctl, max_transfer_bytes=2352).set_read_speed(
        rate, CancellationToken()
    )
    assert calls == [SG_IO, 0x5322]
