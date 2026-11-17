"""Bounded READ CD commands, including two's-complement lead-in addresses."""

from collections.abc import Callable, Iterator

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode
from openaudiocopy.core.layout.edges import MIN_CD_LBA
from openaudiocopy.core.models.units import SECTOR_BYTES, SectorAddress, SectorCount

from .audio import validate_audio_size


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


def read_cd_audio(
    command: Callable[[bytes, int, CancellationToken], bytes],
    start: SectorAddress,
    count: SectorCount,
    maximum_bytes: int,
    cancel: CancellationToken,
    *,
    c2: bool,
) -> bytes:
    stride = SECTOR_BYTES + (294 if c2 else 0)
    chunks = []
    for position, amount in sector_chunks(start, count, maximum_bytes // stride):
        cancel.check()
        cdb = bytearray(12)
        cdb[0], cdb[1], cdb[9] = 0xBE, 4, 0x12 if c2 else 0x10
        cdb[2:6] = (position & 0xFFFFFFFF).to_bytes(4, "big")
        cdb[6:9] = amount.to_bytes(3, "big")
        capacity = amount * stride
        data = command(bytes(cdb), capacity, cancel)
        cancel.check()
        validate_audio_size(data, capacity)
        chunks.append(data)
    return b"".join(chunks)


def read_cd_subchannel(
    command: Callable[[bytes, int, CancellationToken], bytes],
    start: SectorAddress,
    count: SectorCount,
    maximum_bytes: int,
    cancel: CancellationToken,
) -> bytes:
    """Read interleaved raw P-W, splitting commands at the signed LBA boundary."""
    chunks = []
    for position, amount in sector_chunks(start, count, maximum_bytes // 96):
        cancel.check()
        cdb = bytearray(12)
        cdb[0], cdb[10] = 0xBE, 1
        cdb[2:6] = (position & 0xFFFFFFFF).to_bytes(4, "big")
        cdb[6:9] = amount.to_bytes(3, "big")
        capacity = amount * 96
        data = command(bytes(cdb), capacity, cancel)
        cancel.check()
        if len(data) != capacity:
            raise DeviceError(
                DeviceErrorCode.INVALID_RESPONSE,
                "Incomplete READ CD subchannel transfer",
            )
        chunks.append(data)
    return b"".join(chunks)
