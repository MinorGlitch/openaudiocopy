"""The macOS readers send each read method they can and refuse the rest: the
SCSI task path sends every command but Density, the ioctl path only READ CD."""

import ctypes
from types import SimpleNamespace

import pytest
from support.native_harness import MacOSMetadataHarness
from support.overreading import audio_payload
from support.read_cd import read_cd_range

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode
from openaudiocopy.core.models.read_command import AudioReading, ReadMethod
from openaudiocopy.core.models.units import SectorAddress, SectorCount
from openaudiocopy.devices.hardware import HardwareService
from openaudiocopy.devices.hardware.macos.backend import MacOSBackend
from openaudiocopy.devices.hardware.macos.direct import CommandReply, DirectCd
from openaudiocopy.devices.hardware.macos.ioctl import READ_CD, ReadRequest
from openaudiocopy.devices.hardware.macos.ioctl import NativeCd as MacCd
from openaudiocopy.devices.hardware.macos.registry import RegistryDrive
from openaudiocopy.devices.hardware.session import HardwareSession

ILLEGAL_REQUEST = bytes([0x70, 0, 5, 0, 0, 0, 0, 10, 0, 0, 0, 0, 0x21, 0])


class AnsweringOwner:
    """A native SCSI task owner that answers every read with whole sectors."""

    def __init__(self) -> None:
        self.calls: list[tuple[bytes, int, int]] = []
        self.refuse_msf = False
        self.media_unchanged = True
        self.cleanup_error: str | None = None
        self.acquisitions = 0

    def acquire(self, expected_media_id: int, bsd_name: str, cancelled: object) -> None:
        self.acquisitions += 1

    def command(self, cdb: bytes, capacity: int, timeout_ms: int) -> CommandReply:
        self.calls.append((cdb, capacity, timeout_ms))
        if cdb[0] == 0xB9 and self.refuse_msf:
            return 0, 2, 2, 0, ILLEGAL_REQUEST, b""
        return 0, 2, 0, capacity, b"", bytes(capacity)

    def close(self) -> int:
        return 201


@pytest.mark.parametrize(
    ("method", "cdb"),
    [
        (ReadMethod.MMC_3, "BE 04 00 00 03 84 00 00 01 F8 00 00"),
        (ReadMethod.MMC_4, "BE 00 00 00 03 84 00 00 01 F8 00 00"),
        (ReadMethod.READ_10, "28 00 00 00 03 84 00 00 01 00"),
        (ReadMethod.D5, "D5 00 00 00 03 84 00 00 01 00"),
        (ReadMethod.D4_12, "D4 00 00 00 03 84 00 00 00 01 00 00"),
        (ReadMethod.D8, "D8 00 00 00 03 84 00 00 00 01 00 00"),
    ],
)
def test_direct_reads_send_the_method_command_with_the_read_timeout(
    method: ReadMethod, cdb: str
) -> None:
    owner = AnsweringOwner()
    reader = DirectCd(owner)
    token = CancellationToken()

    reader.use_read_method(method, token)
    reader.audio(SectorAddress(900), SectorCount(1), token)

    assert reader.read_method == method
    assert owner.calls == [(bytes.fromhex(cdb), 2352, 30000)]


@pytest.mark.parametrize("method", [ReadMethod.DENSITY_1, ReadMethod.DENSITY_3])
def test_direct_reads_refuse_density(method: ReadMethod) -> None:
    owner = AnsweringOwner()
    reader = DirectCd(owner)
    token = CancellationToken()

    with pytest.raises(DeviceError) as caught:
        reader.use_read_method(method, token)

    assert caught.value.code == DeviceErrorCode.UNSUPPORTED
    assert "mode change this macOS drive path cannot send" in str(caught.value)
    assert reader.read_method == ReadMethod.MMC_1
    assert owner.calls == []


def test_direct_edge_reads_fall_back_to_the_other_form_and_remember_it() -> None:
    owner = AnsweringOwner()
    owner.refuse_msf = True
    reader = DirectCd(owner)
    token = CancellationToken()

    reader.edge_audio(SectorAddress(-2), SectorCount(1), token)
    reader.edge_audio(SectorAddress(-1), SectorCount(1), token)

    commands = [cdb for cdb, _, _ in owner.calls]
    assert [cdb[0] for cdb in commands] == [0xB9, 0xBE, 0xBE]
    assert [read_cd_range(cdb) for cdb in commands] == [(-2, 1), (-2, 1), (-1, 1)]


class MacReads(MacOSMetadataHarness):
    """Answers DKIOCCDREAD, recording each request's sector type and area."""

    def __init__(self) -> None:
        super().__init__()
        self.reads: list[tuple[int, int, int]] = []

    def ioctl(self, fd: int, command: int, payload: bytearray) -> None:
        if command != READ_CD:
            super().ioctl(fd, command, payload)
            return

        request = ReadRequest.from_buffer(payload)
        stride = 2646 if request.sector_area & 0x02 else 2352
        start = request.offset // stride
        count = request.buffer_length // stride
        self.reads.append((start, request.sector_type, request.sector_area))
        data = audio_payload(start, count, stride == 2646)
        ctypes.memmove(request.buffer, data, len(data))


@pytest.mark.parametrize(
    ("method", "sector_type", "sector_area"),
    [
        (ReadMethod.MMC_1, 1, 0x10),
        (ReadMethod.MMC_2, 0, 0x10),
        (ReadMethod.MMC_3, 1, 0xF8),
        (ReadMethod.MMC_4, 0, 0xF8),
    ],
)
@pytest.mark.parametrize("c2", [False, True])
def test_ioctl_reads_map_mmc_methods_onto_the_kernel_request(
    method: ReadMethod, sector_type: int, sector_area: int, c2: bool
) -> None:
    fixture = MacReads()
    reader = MacCd(42, fixture.ioctl)
    token = CancellationToken()

    reader.use_read_method(method, token)
    data = reader.audio(SectorAddress(900), SectorCount(1), token, c2=c2)

    assert data == audio_payload(900, 1, c2)
    expected_area = sector_area | (0x02 if c2 else 0)
    assert fixture.reads == [(900, sector_type, expected_area)]


@pytest.mark.parametrize(
    "method",
    [ReadMethod.READ_10, ReadMethod.DENSITY_2, ReadMethod.D4_10, ReadMethod.D8],
)
def test_ioctl_reads_refuse_every_command_but_read_cd(method: ReadMethod) -> None:
    reader = MacCd(42, MacReads().ioctl)

    with pytest.raises(DeviceError) as caught:
        reader.use_read_method(method, CancellationToken())

    assert caught.value.code == DeviceErrorCode.UNSUPPORTED
    assert "sends only READ CD" in str(caught.value)
    assert reader.read_method == ReadMethod.MMC_1


@pytest.fixture
def no_close(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "openaudiocopy.devices.hardware.macos.ioctl.os",
        SimpleNamespace(close=lambda _: None),
    )


@pytest.mark.usefixtures("no_close")
def test_a_session_reads_through_the_ioctl_path_with_the_chosen_method() -> None:
    fixture = MacReads()
    token = CancellationToken()
    loaded = HardwareService(fixture.backend).load(fixture.devices[0].identifier, token)
    loaded = loaded.with_audio_reading(AudioReading(method=ReadMethod.MMC_4))

    with loaded.open(loaded.layout.media_id) as session:
        session.read(SectorAddress(3), SectorCount(1), token)

    assert fixture.reads == [(3, 0, 0xF8)]


class DirectDrive(MacReads):
    """A drive read through the ioctl path until the SCSI task path owns it."""

    def __init__(self) -> None:
        super().__init__()
        self.owner = AnsweringOwner()
        self.backend = MacOSBackend(
            lambda _cancel: tuple(self.devices),
            lambda _path: MacCd(42, self.ioctl),
            direct_opener=self.open_direct,
        )

    def open_direct(self, drive: RegistryDrive) -> DirectCd:
        return DirectCd(self.owner)


@pytest.mark.usefixtures("no_close")
def test_a_method_chosen_before_ownership_is_used_once_owned() -> None:
    fixture = DirectDrive()
    token = CancellationToken()
    loaded = HardwareService(fixture.backend).load(fixture.devices[0].identifier, token)
    loaded = loaded.with_audio_reading(AudioReading(method=ReadMethod.READ_10))

    with loaded.open(loaded.layout.media_id) as session:
        assert isinstance(session, HardwareSession)
        # The ioctl path cannot send READ(10), but it never reads the audio.
        assert fixture.owner.acquisitions == 0
        session.read(SectorAddress(3), SectorCount(1), token)

        # A later choice goes straight to the owned reader.
        session.use_read_method(ReadMethod.MMC_3, token)
        session.read(SectorAddress(4), SectorCount(1), token)

    assert fixture.owner.acquisitions == 1
    assert fixture.reads == []
    assert [cdb for cdb, _, _ in fixture.owner.calls] == [
        bytes.fromhex("28 00 00 00 00 03 00 00 01 00"),
        bytes.fromhex("BE 04 00 00 00 04 00 00 01 F8 00 00"),
    ]


@pytest.mark.usefixtures("no_close")
def test_density_is_refused_before_ownership_is_taken() -> None:
    fixture = DirectDrive()
    token = CancellationToken()
    loaded = HardwareService(fixture.backend).load(fixture.devices[0].identifier, token)
    loaded = loaded.with_audio_reading(AudioReading(method=ReadMethod.DENSITY_1))

    with pytest.raises(DeviceError) as caught, loaded.open(loaded.layout.media_id):
        pass

    assert caught.value.code == DeviceErrorCode.UNSUPPORTED
    assert fixture.owner.acquisitions == 0
