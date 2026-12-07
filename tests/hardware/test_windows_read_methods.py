"""The Windows adapter reads every method but the default through SCSI pass-through,
falls back between the READ CD forms at the disc's edges, and puts back a block
mode it changed."""

import ctypes

import pytest
from support.native_harness import WindowsHarness
from support.overreading import audio_payload
from support.read_cd import READ_CD_MSF_OPCODE, READ_CD_OPCODE, read_cd_range

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode
from openaudiocopy.core.models.read_command import AudioReading, ReadMethod
from openaudiocopy.core.models.units import SectorAddress, SectorCount
from openaudiocopy.devices.hardware import HardwareService
from openaudiocopy.devices.hardware.windows.scsi import (
    DATA_IN,
    DATA_OUT,
    SCSI_PASS_THROUGH,
    ScsiPassThrough,
)

COMMAND_HANDLE = 43
ILLEGAL_REQUEST = bytes([0x70, 0, 5, 0, 0, 0, 0, 10, 0, 0, 0, 0, 0x21, 0])


class PassThroughDrive(WindowsHarness):
    """Answers SCSI pass-through like a drive with a few rules."""

    def __init__(self) -> None:
        super().__init__()
        # A 256 KiB adapter limit, so the pass-through's own 16 KiB bound applies.
        self.descriptor = b"".join(
            value.to_bytes(4, "little") for value in (32, 32, 262144, 64, 7, 0, 0, 0)
        )
        self.commands: list[bytes] = []
        self.written: list[tuple[bytes, bytes]] = []
        self.refuse_msf = False
        self.density = 0x00
        self.block_length = 2048

    def open_commands(self, path: str) -> int:
        assert path == self.devices[0].path
        return COMMAND_HANDLE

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
        assert handle == COMMAND_HANDLE and capacity == len(payload)
        response = bytearray(payload)
        request = ScsiPassThrough.from_buffer(response)
        cdb = bytes(request.command[: request.command_length])
        start = request.data_offset
        if request.direction == DATA_OUT:
            data = bytes(response[start : start + request.data_length])
            self.written.append((cdb, data))
            self.density, self.block_length = data[8], int.from_bytes(data[13:16])
            return bytes(response)

        assert request.direction == DATA_IN
        self.commands.append(cdb)
        if cdb[0] == READ_CD_MSF_OPCODE and self.refuse_msf:
            sense = request.sense_offset
            response[sense : sense + len(ILLEGAL_REQUEST)] = ILLEGAL_REQUEST
            request.status, request.sense_length = 2, len(ILLEGAL_REQUEST)
            return bytes(response)
        if cdb[0] == 0x5A:
            reply = bytes(7) + b"\x08" + bytes([self.density]) + bytes(4)
            reply += self.block_length.to_bytes(3, "big")
        elif cdb[0] in (READ_CD_OPCODE, READ_CD_MSF_OPCODE):
            first, count = read_cd_range(cdb)
            reply = audio_payload(first, count, bool(cdb[9] & 0x02))
        else:
            first = int.from_bytes(cdb[2:6], "big", signed=True)
            reply = audio_payload(first, request.data_length // 2352, False)
        response[start : start + len(reply)] = reply
        request.data_length = len(reply)
        return bytes(response)


@pytest.mark.parametrize(
    ("method", "cdb"),
    [
        (ReadMethod.MMC_2, "BE 00 00 00 03 84 00 00 01 10 00 00"),
        (ReadMethod.MMC_3, "BE 04 00 00 03 84 00 00 01 F8 00 00"),
        (ReadMethod.MMC_4, "BE 00 00 00 03 84 00 00 01 F8 00 00"),
        (ReadMethod.READ_10, "28 00 00 00 03 84 00 00 01 00"),
        (ReadMethod.D4_10, "D4 00 00 00 03 84 00 00 01 00"),
        (ReadMethod.D8, "D8 00 00 00 03 84 00 00 00 01 00 00"),
    ],
)
def test_a_chosen_method_reads_through_pass_through(
    method: ReadMethod, cdb: str
) -> None:
    drive = PassThroughDrive()
    reader = drive.open(drive.devices[0])
    token = CancellationToken()

    reader.use_read_method(method, token)
    data = reader.audio(SectorAddress(900), SectorCount(1), token)

    assert data == audio_payload(900, 1, False)
    assert drive.commands == [bytes.fromhex(cdb)]
    assert drive.requests == []
    reader.close()


def test_the_default_method_keeps_the_class_driver_raw_read() -> None:
    drive = PassThroughDrive()
    reader = drive.open(drive.devices[0])
    token = CancellationToken()

    reader.use_read_method(ReadMethod.MMC_3, token)
    reader.audio(SectorAddress(2), SectorCount(1), token)
    reader.use_read_method(ReadMethod.MMC_1, token)
    reader.audio(SectorAddress(2), SectorCount(1), token)

    assert len(drive.commands) == 1
    assert [request.disk_offset for request in drive.requests] == [2 * 2048]
    reader.close()


def test_a_session_reads_with_the_drive_audio_reading() -> None:
    drive = PassThroughDrive()
    token = CancellationToken()
    loaded = HardwareService(drive.backend).load(drive.devices[0].identifier, token)
    loaded = loaded.with_audio_reading(AudioReading(method=ReadMethod.MMC_4))

    with loaded.open(loaded.layout.media_id) as session:
        session.read(SectorAddress(3), SectorCount(2), token)

    assert drive.commands == [bytes.fromhex("BE 00 00 00 00 03 00 00 02 F8 00 00")]
    assert drive.requests == []


def test_density_switches_to_audio_blocks_and_puts_the_old_mode_back() -> None:
    drive = PassThroughDrive()
    reader = drive.open(drive.devices[0])
    token = CancellationToken()

    reader.use_read_method(ReadMethod.DENSITY_1, token)
    reader.audio(SectorAddress(10), SectorCount(2), token)
    reader.audio(SectorAddress(12), SectorCount(2), token)
    assert (drive.density, drive.block_length) == (0x04, 2352)
    reader.close()

    # MODE SENSE, then READ(10) in audio blocks; MODE SELECT sends data out.
    assert [cdb[0] for cdb in drive.commands] == [0x5A, 0x28, 0x28]
    assert [cdb for cdb, _ in drive.written] == [
        bytes.fromhex("55 10 00 00 00 00 00 00 10 00")
    ] * 2
    assert [(data[8], data[13:16]) for _, data in drive.written] == [
        (0x04, (2352).to_bytes(3, "big")),
        (0x00, (2048).to_bytes(3, "big")),
    ]
    assert (drive.density, drive.block_length) == (0x00, 2048)
    assert sorted(drive.closed) == [42, COMMAND_HANDLE]


def test_changing_method_leaves_audio_blocks_before_the_next_read() -> None:
    drive = PassThroughDrive()
    reader = drive.open(drive.devices[0])
    token = CancellationToken()

    reader.use_read_method(ReadMethod.DENSITY_2, token)
    reader.audio(SectorAddress(10), SectorCount(1), token)
    reader.use_read_method(ReadMethod.READ_10, token)

    assert (drive.density, drive.block_length) == (0x00, 2048)
    assert len(drive.written) == 2
    reader.close()
    assert len(drive.written) == 2


def test_an_edge_read_falls_back_to_the_other_form_and_remembers_it() -> None:
    drive = PassThroughDrive()
    drive.refuse_msf = True
    reader = drive.open(drive.devices[0])
    token = CancellationToken()

    data = reader.edge_audio(SectorAddress(-2), SectorCount(1), token)
    reader.edge_audio(SectorAddress(-1), SectorCount(1), token)

    assert data == audio_payload(-2, 1, False)
    assert [cdb[0] for cdb in drive.commands] == [0xB9, 0xBE, 0xBE]
    assert [read_cd_range(cdb) for cdb in drive.commands] == [(-2, 1)] * 2 + [(-1, 1)]

    # Another method starts again with the likelier form.
    drive.commands.clear()
    reader.use_read_method(ReadMethod.MMC_2, token)
    reader.edge_audio(SectorAddress(-2), SectorCount(1), token)
    assert [cdb[0] for cdb in drive.commands] == [0xB9, 0xBE]
    reader.close()


def test_methods_other_than_read_cd_refuse_c2() -> None:
    drive = PassThroughDrive()
    reader = drive.open(drive.devices[0])
    token = CancellationToken()

    reader.use_read_method(ReadMethod.READ_10, token)
    with pytest.raises(DeviceError) as caught:
        reader.audio(SectorAddress(10), SectorCount(1), token, c2=True)

    assert caught.value.code == DeviceErrorCode.UNSUPPORTED
    assert drive.commands == []
    reader.close()


def test_pass_through_places_data_out_after_the_sense_area() -> None:
    drive = PassThroughDrive()
    reader = drive.open(drive.devices[0])
    token = CancellationToken()
    reader.use_read_method(ReadMethod.DENSITY_3, token)
    sent: list[ScsiPassThrough] = []
    answer = drive.control

    def control(
        handle: int,
        command: int,
        payload: bytes,
        capacity: int,
        *,
        alignment: int = 1,
    ) -> bytes:
        if command == SCSI_PASS_THROUGH:
            sent.append(ScsiPassThrough.from_buffer_copy(payload))
        return answer(handle, command, payload, capacity, alignment=alignment)

    drive.control = control  # type: ignore[method-assign]
    reader.audio(SectorAddress(10), SectorCount(1), token)

    select = next(request for request in sent if request.direction == DATA_OUT)
    assert select.data_length == 16
    assert select.data_offset % 4096 == 0
    assert select.data_offset >= ctypes.sizeof(ScsiPassThrough) + 64
    reader.close()
