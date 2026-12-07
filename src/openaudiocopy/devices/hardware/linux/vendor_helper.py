"""Send vendor read commands to one optical drive, run as root through pkexec.

Linux lets an ordinary user send only standard MMC commands to a drive. The
vendor audio reads D4, D5 and D8 need CAP_SYS_RAWIO. OpenAudioCopy starts this
script through pkexec when a user allows vendor commands, so the desktop asks
for an administrator password once and the application keeps running.

The script is deliberately narrow and uses only the standard library:

- It serves exactly one optical drive, given by path and device number, and
  checks that the node is that drive.
- It accepts only the vendor audio read opcodes, reads data in and never
  sends data out, and bounds every transfer.
- It opens the drive for each command and closes it after, so the disc can
  still be ejected.
- It reads requests from standard input and exits when that closes, which
  happens when OpenAudioCopy ends. The password is asked once per run.

Requests and replies are one JSON object per line. A request carries the
command bytes and the transfer length; a reply carries the data or the SCSI
sense bytes, base64 encoded.

    python3 -I vendor_helper.py /dev/sr0 11 0
"""

import base64
import ctypes
import fcntl
import json
import os
import stat
import sys
from collections.abc import Callable, Iterable
from typing import TextIO

SG_IO = 0x2285
SG_DXFER_FROM_DEV = -3
# D4 and D5 of NEC and Matsushita era drives, and D8 of Plextor and Sony era
# drives, in the command lengths the reader sends.
ALLOWED = {(0xD4, 10), (0xD4, 12), (0xD5, 10), (0xD8, 12)}
# 64 sectors of 2352 bytes, the reader's largest transfer.
MAX_TRANSFER = 64 * 2352
TIMEOUT_MS = 15_000
OPTICAL_TYPE = "5"


class SgRequest(ctypes.Structure):
    _fields_ = [
        ("interface_id", ctypes.c_int32),
        ("direction", ctypes.c_int32),
        ("command_length", ctypes.c_uint8),
        ("sense_capacity", ctypes.c_uint8),
        ("iovec_count", ctypes.c_uint16),
        ("data_length", ctypes.c_uint32),
        ("data", ctypes.c_void_p),
        ("command", ctypes.c_void_p),
        ("sense", ctypes.c_void_p),
        ("timeout", ctypes.c_uint32),
        ("flags", ctypes.c_uint32),
        ("pack_id", ctypes.c_int32),
        ("user_pointer", ctypes.c_void_p),
        ("status", ctypes.c_uint8),
        ("masked_status", ctypes.c_uint8),
        ("message_status", ctypes.c_uint8),
        ("sense_length", ctypes.c_uint8),
        ("host_status", ctypes.c_uint16),
        ("driver_status", ctypes.c_uint16),
        ("residual", ctypes.c_int32),
        ("duration", ctypes.c_uint32),
        ("info", ctypes.c_uint32),
    ]


def open_drive(path: str, major: int, minor: int) -> int:
    """Open the drive read-only, refusing anything but that optical drive."""
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC | os.O_NOFOLLOW)
    try:
        info = os.fstat(fd)
        if not stat.S_ISBLK(info.st_mode) or (
            os.major(info.st_rdev),
            os.minor(info.st_rdev),
        ) != (major, minor):
            raise PermissionError("The device node is not the requested drive")
        kind = f"/sys/dev/block/{major}:{minor}/device/type"
        with open(kind, encoding="ascii") as source:
            if source.read().strip() != OPTICAL_TYPE:
                raise PermissionError("The device is not an optical drive")
    except BaseException:
        os.close(fd)
        raise
    return fd


def check(cdb: bytes, capacity: int) -> None:
    if not cdb or (cdb[0], len(cdb)) not in ALLOWED:
        raise PermissionError("Only vendor audio read commands are allowed")
    if not 0 < capacity <= MAX_TRANSFER:
        raise PermissionError("The transfer is outside the allowed size")


def send(fd: int, cdb: bytes, capacity: int) -> dict[str, object]:
    data = ctypes.create_string_buffer(capacity)
    command = ctypes.create_string_buffer(cdb)
    sense = ctypes.create_string_buffer(64)
    request = SgRequest()
    request.interface_id = ord("S")
    request.direction = SG_DXFER_FROM_DEV
    request.command_length = len(cdb)
    request.sense_capacity = 64
    request.data_length = capacity
    request.data = ctypes.addressof(data)
    request.command = ctypes.addressof(command)
    request.sense = ctypes.addressof(sense)
    request.timeout = TIMEOUT_MS
    payload = bytearray(bytes(request))
    fcntl.ioctl(fd, SG_IO, payload, True)
    result = SgRequest.from_buffer_copy(payload)

    received = max(0, min(capacity, capacity - result.residual))
    return {
        "status": result.status,
        "host_status": result.host_status,
        "driver_status": result.driver_status,
        "info": result.info,
        "sense": base64.b64encode(sense.raw[: min(64, result.sense_length)]).decode(),
        "data": base64.b64encode(data.raw[:received]).decode(),
    }


def serve(
    opener: Callable[[], int],
    requests: Iterable[str],
    replies: TextIO,
    closer: Callable[[int], None] = os.close,
) -> None:
    """Answer each request, opening the drive only for its command.

    Holding the drive open between commands would keep the disc from being
    ejected while OpenAudioCopy runs, and the helper lives that long.
    """
    for line in requests:
        try:
            request = json.loads(line)
            cdb = base64.b64decode(request["cdb"], validate=True)
            capacity = int(request["capacity"])
            check(cdb, capacity)
            fd = opener()
            try:
                reply = send(fd, cdb, capacity)
            finally:
                closer(fd)
        except OSError as error:
            reply = {"error": error.strerror or str(error), "errno": error.errno}
        except (ValueError, KeyError, TypeError) as error:
            reply = {"error": f"Invalid request: {error}"}
        replies.write(json.dumps(reply) + "\n")
        replies.flush()


def main(arguments: list[str]) -> int:
    if len(arguments) != 3:
        sys.stderr.write("usage: vendor_helper.py DEVICE MAJOR MINOR\n")
        return 2
    path, major, minor = arguments[0], int(arguments[1]), int(arguments[2])
    try:
        os.close(open_drive(path, major, minor))
    except OSError as error:
        sys.stdout.write(json.dumps({"error": str(error)}) + "\n")
        return 1

    sys.stdout.write(json.dumps({"ready": True}) + "\n")
    sys.stdout.flush()
    serve(lambda: open_drive(path, major, minor), sys.stdin, sys.stdout)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
