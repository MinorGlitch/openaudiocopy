"""Replay recorded drive exchanges beneath the real readers.

A recording holds what an operating system and a real drive returned to each
of the reader's requests; see tests/fixtures/drives/README.md. Replaying it
answers the same requests the same way, so the reader's own code decides what
the replies mean.
"""

import ctypes
import json
import os
import random
from pathlib import Path
from typing import Any

from openaudiocopy.core.models.units import SECTOR_BYTES
from openaudiocopy.devices.hardware.linux.native import SG_IO, SgRequest
from openaudiocopy.devices.hardware.windows.abi import RAW_READ, RawReadInfo
from openaudiocopy.devices.hardware.windows.errors import device_error
from openaudiocopy.devices.hardware.windows.scsi import (
    DATA_IN,
    SCSI_PASS_THROUGH,
    ScsiPassThrough,
)

FIXTURES = Path(__file__).parents[1] / "fixtures/drives"
WINDOWS_USB_DVD_RW = "windows-usb-dvd-rw.json"
LINUX_USB_DVD_RW = "linux-usb-dvd-rw.json"


def load_recording(name: str) -> dict[str, Any]:
    return json.loads((FIXTURES / name).read_text())


def recorded_exchange(recording: dict[str, Any], operation: str) -> dict[str, Any]:
    """The first exchange recorded for an operation, as the recorder named it."""
    return next(
        entry for entry in recording["exchanges"] if entry["operation"] == operation
    )


class RecordedWindowsKernel:
    """Answers the Windows reader's DeviceIoControl calls from a recording.

    Requests are matched exactly. One the recording never saw fails the test:
    the reader asked Windows for something the real driver was not asked.
    Audio is generated; each sector is followed by its recorded C2 bytes.
    """

    READ_HANDLE = 1
    COMMAND_HANDLE = 2

    def __init__(self, recording: dict[str, Any]) -> None:
        self.exchanges = recording["exchanges"]
        self.audio = random.Random(1000)
        self.closed: list[int] = []

    def open(self, path: str) -> int:
        return self.READ_HANDLE

    def open_commands(self, path: str) -> int:
        return self.COMMAND_HANDLE

    def close(self, handle: int) -> None:
        self.closed.append(handle)

    def control(
        self,
        handle: int,
        command: int,
        payload: bytes,
        capacity: int,
        *,
        alignment: int = 1,
    ) -> bytes:
        if command == SCSI_PASS_THROUGH:
            assert handle == self.COMMAND_HANDLE
            return self._pass_through(payload)

        assert handle == self.READ_HANDLE
        for entry in self.exchanges:
            if (
                entry["call"] == "control"
                and int(entry["code"], 16) == command
                and bytes.fromhex(entry["payload"]) == payload
                and entry["capacity"] == capacity
            ):
                return self._reply(entry, command)
        raise AssertionError(
            f"No recorded reply to control code {command:#x} "
            f"with input {payload.hex()} and capacity {capacity}"
        )

    def _reply(self, entry: dict[str, Any], command: int) -> bytes:
        if entry.get("windows_error") is not None:
            raise device_error(entry["windows_error"], "Optical device command")
        if command != RAW_READ:
            return bytes.fromhex(entry["reply"])

        request = RawReadInfo.from_buffer_copy(bytes.fromhex(entry["payload"]))
        assert len(entry["sector_tails"]) == request.sector_count
        return b"".join(
            self.audio.randbytes(SECTOR_BYTES) + bytes.fromhex(tail)
            for tail in entry["sector_tails"]
        )

    def _pass_through(self, payload: bytes) -> bytes:
        response = bytearray(payload)
        request = ScsiPassThrough.from_buffer(response)
        cdb = bytes(request.command[: request.command_length])
        data_in = request.data_length if request.direction == DATA_IN else 0
        entry = next(
            (
                item
                for item in self.exchanges
                if item["call"] == "scsi"
                and bytes.fromhex(item["cdb"]) == cdb
                and item["data_in"] == data_in
            ),
            None,
        )
        if entry is None:
            raise AssertionError(
                f"No recorded reply to SCSI command {cdb.hex()} for {data_in} bytes"
            )

        if entry["status"]:
            sense = bytes.fromhex(entry["sense"])
            start = request.sense_offset
            response[start : start + len(sense)] = sense
            request.status, request.sense_length = entry["status"], len(sense)
        else:
            data = bytes.fromhex(entry["data"])
            start = request.data_offset
            response[start : start + len(data)] = data
            request.data_length = len(data)
        return bytes(response)


class RecordedLinuxIoctl:
    """Answers the Linux reader's ioctl calls from a recording.

    Requests are matched exactly, SG_IO by command bytes and data length. One
    the recording never saw fails the test. Audio is generated; with C2, each
    sector is followed by its recorded C2 bytes.
    """

    def __init__(self, recording: dict[str, Any]) -> None:
        self.exchanges = recording["exchanges"]
        self.audio = random.Random(1000)
        self.commands: list[bytes] = []

    def __call__(self, fd: int, code: int, argument: int | bytearray) -> int:
        if code == SG_IO:
            assert isinstance(argument, bytearray)
            return self._scsi(argument)

        for entry in self.exchanges:
            if entry["call"] != "ioctl" or int(entry["code"], 16) != code:
                continue
            if isinstance(argument, int):
                if entry.get("argument") != argument:
                    continue
            elif entry.get("buffer") != argument.hex():
                continue

            if entry.get("errno") is not None:
                raise OSError(entry["errno"], os.strerror(entry["errno"]))
            if "reply" in entry:
                assert isinstance(argument, bytearray)
                argument[:] = bytes.fromhex(entry["reply"])
            return entry["result"]
        raise AssertionError(f"No recorded reply to ioctl {code:#x} with {argument!r}")

    def _scsi(self, argument: bytearray) -> int:
        request = SgRequest.from_buffer(argument)
        cdb = ctypes.string_at(request.command, request.command_length)
        data_in = request.data_length if request.direction == -3 else 0
        entry = next(
            (
                item
                for item in self.exchanges
                if item["call"] == "scsi"
                and bytes.fromhex(item["cdb"]) == cdb
                and item["data_in"] == data_in
            ),
            None,
        )
        if entry is None:
            raise AssertionError(
                f"No recorded reply to SCSI command {cdb.hex()} for {data_in} bytes"
            )
        self.commands.append(cdb)

        request.status = entry["status"]
        request.host_status = entry["host_status"]
        request.driver_status = entry["driver_status"]
        request.info = entry["info"]
        sense = bytes.fromhex(entry.get("sense", ""))
        ctypes.memmove(request.sense, sense, len(sense))
        request.sense_length = len(sense)
        if data_in and entry["status"]:
            request.residual = data_in
        elif data_in:
            data = self._data(entry, cdb)
            ctypes.memmove(request.data, data, len(data))
            request.residual = data_in - len(data)
        return entry["result"]

    def _data(self, entry: dict[str, Any], cdb: bytes) -> bytes:
        if "data" in entry:
            return bytes.fromhex(entry["data"])
        if "sector_tails" not in entry:
            return self.audio.randbytes(entry["data_length"])

        count = int.from_bytes(cdb[6:9], "big")
        assert len(entry["sector_tails"]) == count
        return b"".join(
            self.audio.randbytes(SECTOR_BYTES) + bytes.fromhex(tail)
            for tail in entry["sector_tails"]
        )
