"""The Linux adapter reads with the chosen method, falls back between the READ CD
forms at the disc's edges, and puts back a block mode it changed."""

import ctypes
import sys
from pathlib import Path

import pytest
from support.read_cd import read_cd_range

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode
from openaudiocopy.core.models.read_command import ReadMethod
from openaudiocopy.core.models.units import SectorAddress, SectorCount
from openaudiocopy.devices.hardware.audio import swap_channels
from openaudiocopy.devices.hardware.linux import native
from openaudiocopy.devices.hardware.linux.discovery import LinuxDevice
from openaudiocopy.devices.hardware.linux.native import SG_IO, NativeCd, SgRequest
from openaudiocopy.devices.hardware.mmc_audio import EdgeAddressing, read_cd_audio
from openaudiocopy.devices.hardware.read_commands import Addressing

ILLEGAL_REQUEST = bytes([0x70, 0, 5, 0, 0, 0, 0, 10, 0, 0, 0, 0, 0x21, 0])


class FakeDrive:
    """Answers SG_IO like a drive with a few rules, recording every command."""

    def __init__(self) -> None:
        self.commands: list[bytes] = []
        self.written: list[tuple[bytes, bytes]] = []
        self.refuse_negative_lba = False
        self.density = 0x00
        self.block_length = 2048

    def __call__(self, fd: int, code: int, argument: int | bytearray) -> int:
        assert code == SG_IO and isinstance(argument, bytearray)
        request = SgRequest.from_buffer(argument)
        cdb = ctypes.string_at(request.command, request.command_length)
        if request.direction == native.SG_DXFER_TO_DEV:
            data = ctypes.string_at(request.data, request.data_length)
            self.written.append((cdb, data))
            self.density, self.block_length = data[8], int.from_bytes(data[13:16])
            return 0

        self.commands.append(cdb)
        if cdb[0] == 0x5A:
            reply = bytes(7) + b"\x08" + bytes([self.density]) + bytes(4)
            reply += self.block_length.to_bytes(3, "big")
        elif cdb[0] == 0xBE and self.refuse_negative_lba and cdb[2] & 0x80:
            ctypes.memmove(request.sense, ILLEGAL_REQUEST, len(ILLEGAL_REQUEST))
            request.status, request.sense_length = 2, len(ILLEGAL_REQUEST)
            return 0
        else:
            reply = bytes([cdb[0]]) * request.data_length
        ctypes.memmove(request.data, reply, len(reply))
        return 0


class FakeVendor:
    def __init__(self) -> None:
        self.commands: list[bytes] = []
        self.closed = False

    def command(self, cdb: bytes, capacity: int, cancel: CancellationToken) -> bytes:
        self.commands.append(cdb)
        return b"\xd8" * capacity

    def close(self) -> None:
        self.closed = True


def reader(
    drive: FakeDrive, tmp_path: Path, vendor: FakeVendor | None = None
) -> NativeCd:
    node = tmp_path / "sr0"
    node.write_bytes(b"")
    device = LinuxDevice("linux:sr0", "Reader", str(node), 11, 0, tmp_path)
    return NativeCd(
        3,
        drive,
        lambda _fd: None,
        max_transfer_bytes=64 * 2352,
        device=device,
        vendor=vendor,  # type: ignore[arg-type]
    )


def test_an_edge_read_falls_back_to_the_other_form_and_remembers_it(
    tmp_path: Path,
) -> None:
    drive = FakeDrive()
    cd = reader(drive, tmp_path)
    token = CancellationToken()

    # Before zero READ CD MSF is the first form and works.
    cd.edge_audio(SectorAddress(-2), SectorCount(1), token)
    assert [cdb[0] for cdb in drive.commands] == [0xB9]

    # A drive that refuses MSF past the lead-out never gets it: LBA is tried first.
    drive.commands.clear()
    cd.edge_audio(SectorAddress(1000), SectorCount(1), token)
    assert [read_cd_range(cdb) for cdb in drive.commands] == [(1000, 1)]
    assert drive.commands[0][0] == 0xBE


def test_a_drive_that_refuses_one_form_gets_the_other_and_keeps_it() -> None:
    edges = EdgeAddressing()
    edges.accepted(-1, Addressing.LBA)  # A drive that once answered a block address.
    sent: list[bytes] = []

    def command(cdb: bytes, capacity: int, cancel: CancellationToken) -> bytes:
        sent.append(cdb)
        if cdb[0] == 0xBE:
            raise DeviceError(DeviceErrorCode.UNSUPPORTED, "SCSI sense 05/21/00")
        return bytes(capacity)

    token = CancellationToken()
    read_cd_audio(
        command, SectorAddress(-2), SectorCount(1), 2352, token, c2=False, edges=edges
    )
    read_cd_audio(
        command, SectorAddress(-1), SectorCount(1), 2352, token, c2=False, edges=edges
    )

    assert [cdb[0] for cdb in sent] == [0xBE, 0xB9, 0xB9]


def test_ordinary_reads_send_each_command_once() -> None:
    sent: list[bytes] = []

    def command(cdb: bytes, capacity: int, cancel: CancellationToken) -> bytes:
        sent.append(cdb)
        raise DeviceError(DeviceErrorCode.UNSUPPORTED, "SCSI sense 05/24/00")

    with pytest.raises(DeviceError):
        read_cd_audio(
            command,
            SectorAddress(10),
            SectorCount(1),
            2352,
            CancellationToken(),
            c2=False,
        )
    assert len(sent) == 1


def test_vendor_commands_go_through_the_root_helper(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(native.VendorChannel, "needed", staticmethod(lambda: True))
    drive, vendor = FakeDrive(), FakeVendor()
    cd = reader(drive, tmp_path, vendor)
    token = CancellationToken()

    cd.use_read_method(ReadMethod.D8, token)
    assert cd.audio(SectorAddress(10), SectorCount(1), token) == b"\xd8" * 2352
    cd.close()

    assert drive.commands == []
    assert vendor.commands[0][0] == 0xD8
    assert vendor.closed


@pytest.mark.skipif(
    sys.platform == "win32", reason="the Linux reader opens the drive with POSIX flags"
)
def test_density_switches_to_audio_blocks_and_puts_the_old_mode_back(
    tmp_path: Path,
) -> None:
    drive = FakeDrive()
    cd = reader(drive, tmp_path)
    token = CancellationToken()

    cd.use_read_method(ReadMethod.DENSITY_1, token)
    cd.audio(SectorAddress(10), SectorCount(2), token)
    cd.audio(SectorAddress(12), SectorCount(2), token)
    assert (drive.density, drive.block_length) == (0x04, 2352)
    cd.close()

    assert (drive.density, drive.block_length) == (0x00, 2048)
    assert [cdb[0] for cdb, _data in drive.written] == [0x55, 0x55]
    assert [cdb[0] for cdb in drive.commands] == [0x5A, 0x28, 0x28]


def test_chosen_layout_fixes_swap_channels_and_their_c2_flags() -> None:
    pcm = bytes([1, 2, 3, 4]) * 2
    masks = bytes([0b1100, 0b0001])

    swapped, flags = swap_channels(pcm, masks)

    assert swapped == bytes([3, 4, 1, 2]) * 2
    assert flags == bytes([0b0011, 0b0100])


def test_an_unknown_method_on_a_path_without_choice_is_refused() -> None:
    from openaudiocopy.core.models.disc import DriveInfo
    from openaudiocopy.devices.hardware.connection import SequentialConnection

    class PlainReader:
        def generation(self, cancel: CancellationToken) -> str:
            return "1"

        def toc(self, cancel: CancellationToken) -> bytes:
            return b""

        def audio(self, *args: object, **kwargs: object) -> bytes:
            return b""

        def close(self) -> None:
            pass

    connection = SequentialConnection(DriveInfo("x", "x", False), PlainReader())
    connection.use_read_method(ReadMethod.MMC_1, CancellationToken())
    with pytest.raises(DeviceError) as caught:
        connection.use_read_method(ReadMethod.D8, CancellationToken())
    assert caught.value.code == DeviceErrorCode.UNSUPPORTED


def test_the_adapter_reports_the_form_the_drive_answered(tmp_path: Path) -> None:
    drive = FakeDrive()
    drive.refuse_negative_lba = True
    cd = reader(drive, tmp_path)
    token = CancellationToken()
    assert cd.edge_forms().before_zero is None

    cd.edge_audio(SectorAddress(-2), SectorCount(1), token)
    cd.edge_audio(SectorAddress(1000), SectorCount(1), token)

    assert cd.edge_forms().before_zero == Addressing.MSF
    assert cd.edge_forms().from_zero == Addressing.LBA
