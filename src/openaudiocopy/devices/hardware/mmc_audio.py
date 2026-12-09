"""Bounded audio and subchannel reads, with each drive's read method.

Reads are split at the transfer limit and at sector zero. At the disc's edges
READ CD has two forms, and drives differ in which they accept: many refuse a
negative READ CD address but read the first track's pregap by MSF, and a drive
may answer only one form past the lead-out. An edge read tries the likelier
form first, falls back to the other when the drive rejects the command, and
remembers what worked for the next edge read.
"""

from collections.abc import Callable, Iterator
from dataclasses import replace

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode
from openaudiocopy.core.layout.edges import MIN_CD_LBA
from openaudiocopy.core.models.read_command import DEFAULT_METHOD, ReadMethod
from openaudiocopy.core.models.units import SECTOR_BYTES, SectorAddress, SectorCount

from .audio import validate_audio_size
from .read_commands import (
    ANY_SECTOR,
    CD_DA,
    Addressing,
    EdgeForms,
    audio_command,
    read_cd_command,
)

Command = Callable[[bytes, int, CancellationToken], bytes]
C2_BYTES = 294
# MMC's "C2 and block error" data after each sector: the pointers, a byte that
# is their OR, and a pad byte whose value is undefined.
C2_BLOCK_ERROR_BYTES = C2_BYTES + 2

__all__ = [
    "ANY_SECTOR",
    "CD_DA",
    "EdgeAddressing",
    "EdgeForms",
    "pointers_from_block_error_data",
    "read_cd_audio",
    "read_cd_command",
    "read_cd_subchannel",
    "sector_chunks",
    "validate_sector_range",
]


def pointers_from_block_error_data(sectors: bytes) -> bytes:
    """Audio and C2 pointers from sectors read with C2 and block-error data.

    Each sector holds its audio, the 294 pointer bytes, the block-error byte
    and the pad byte. The result holds each sector's audio and pointers, the
    format every reader returns. A block-error byte that disagrees with its
    pointers makes the read invalid.
    """
    stride = SECTOR_BYTES + C2_BLOCK_ERROR_BYTES
    if len(sectors) % stride:
        raise DeviceError(
            DeviceErrorCode.INVALID_RESPONSE, "Incomplete C2 and block-error sector"
        )

    chunks = []
    for offset in range(0, len(sectors), stride):
        pointers_end = offset + SECTOR_BYTES + C2_BYTES
        pointers = sectors[offset + SECTOR_BYTES : pointers_end]
        if bool(sectors[pointers_end]) != any(pointers):
            raise DeviceError(
                DeviceErrorCode.INVALID_RESPONSE,
                "Inconsistent C2 block-error summary",
            )
        chunks.append(sectors[offset : offset + SECTOR_BYTES] + pointers)
    return b"".join(chunks)


def validate_sector_range(start: SectorAddress, count: SectorCount) -> None:
    if (
        type(start) is not int
        or type(count) is not int
        or not MIN_CD_LBA <= start <= 0xFFFFFFFF
        or not 1 <= count <= 64
        or start + count > 0x100000000
    ):
        raise DeviceError(
            DeviceErrorCode.OUT_OF_RANGE, "Invalid native CD sector range"
        )


def sector_chunks(
    start: SectorAddress,
    count: SectorCount,
    maximum: int,
) -> Iterator[tuple[int, int]]:
    validate_sector_range(start, count)
    if maximum < 1:
        raise DeviceError(
            DeviceErrorCode.UNSUPPORTED, "Transfer limit cannot fit a sector"
        )
    while count:
        amount = min(count, maximum, -start if start < 0 else count)
        yield start, amount
        start = SectorAddress(start + amount)
        count = SectorCount(count - amount)


class EdgeAddressing:
    """The READ CD forms one drive answers at the disc's edges, likeliest first.

    Before sector zero MSF comes first; past the lead-out the block address
    comes first. A form the drive accepted moves to the front.
    """

    def __init__(self) -> None:
        self._before_zero = [Addressing.MSF, Addressing.LBA]
        self._from_zero = [Addressing.LBA, Addressing.MSF]
        self.answered = EdgeForms()

    def order(self, position: int) -> tuple[Addressing, ...]:
        return tuple(self._before_zero if position < 0 else self._from_zero)

    def accepted(self, position: int, addressing: Addressing) -> None:
        forms = self._before_zero if position < 0 else self._from_zero
        forms.remove(addressing)
        forms.insert(0, addressing)
        if position < 0:
            self.answered = replace(self.answered, before_zero=addressing)
        else:
            self.answered = replace(self.answered, from_zero=addressing)


def read_cd_audio(
    command: Command,
    start: SectorAddress,
    count: SectorCount,
    maximum_bytes: int,
    cancel: CancellationToken,
    *,
    c2: bool,
    method: ReadMethod = DEFAULT_METHOD,
    edges: EdgeAddressing | None = None,
) -> bytes:
    """Read audio sectors with one method.

    With edge addressing, READ CD tries its other form when the drive rejects
    the first one. Ordinary reads inside the program area pass no edge
    addressing and send each command once.
    """
    stride = SECTOR_BYTES + (C2_BYTES if c2 else 0)
    chunks = []
    for position, amount in sector_chunks(start, count, maximum_bytes // stride):
        cancel.check()
        capacity = amount * stride
        data = _read_chunk(
            command, method, position, amount, capacity, cancel, c2=c2, edges=edges
        )
        cancel.check()
        validate_audio_size(data, capacity)
        chunks.append(data)
    return b"".join(chunks)


def _read_chunk(
    command: Command,
    method: ReadMethod,
    position: int,
    amount: int,
    capacity: int,
    cancel: CancellationToken,
    *,
    c2: bool,
    edges: EdgeAddressing | None,
) -> bytes:
    if edges is None or not method.read_cd:
        cdb = audio_command(method, position, amount, c2=c2)
        return command(cdb, capacity, cancel)

    refused: DeviceError | None = None
    for addressing in edges.order(position):
        try:
            cdb = audio_command(method, position, amount, c2=c2, addressing=addressing)
            data = command(cdb, capacity, cancel)
        except DeviceError as error:
            # Only a rejected command earns the other form; a failed read of a
            # sector the drive accepted is a real read error.
            if error.code != DeviceErrorCode.UNSUPPORTED:
                raise
            refused = refused or error
            continue
        edges.accepted(position, addressing)
        return data
    assert refused is not None
    raise refused


def read_cd_subchannel(
    command: Command,
    start: SectorAddress,
    count: SectorCount,
    maximum_bytes: int,
    cancel: CancellationToken,
) -> bytes:
    """Read interleaved raw P-W, splitting commands at sector zero."""
    chunks = []
    for position, amount in sector_chunks(start, count, maximum_bytes // 96):
        cancel.check()
        cdb = read_cd_command(
            position, amount, sector_type=ANY_SECTOR, main_channel=0, subchannel=1
        )
        capacity = amount * 96
        data = command(cdb, capacity, cancel)
        cancel.check()
        if len(data) != capacity:
            raise DeviceError(
                DeviceErrorCode.INVALID_RESPONSE,
                "Incomplete READ CD subchannel transfer",
            )
        chunks.append(data)
    return b"".join(chunks)
