"""Bounded READ CD commands, including the first track's pregap before zero."""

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


# READ CD, and READ CD MSF for the positions before zero.
READ_CD_OPCODES = (0xBE, 0xB9)
# Expected sector types of READ CD and READ CD MSF.
ANY_SECTOR = 0
CD_DA = 1


def read_cd_command(
    position: int,
    amount: int,
    *,
    sector_type: int,
    main_channel: int,
    subchannel: int,
) -> bytes:
    """READ CD for positions from zero, and READ CD MSF before zero.

    Drives refuse a negative address in READ CD, but read the first track's
    pregap when it is addressed as 00:00:00 to 00:01:74. The chunks never cross
    zero, so each command uses one form.
    """
    cdb = bytearray(12)
    cdb[1] = sector_type << 2
    cdb[9], cdb[10] = main_channel, subchannel
    if position >= 0:
        cdb[0] = 0xBE
        cdb[2:6] = position.to_bytes(4, "big")
        cdb[6:9] = amount.to_bytes(3, "big")
    else:
        cdb[0] = 0xB9
        cdb[3:6] = _msf(position)
        cdb[6:9] = _msf(position + amount)
    return bytes(cdb)


def _msf(position: int) -> bytes:
    """Minute, second and frame of an address, counted from the pregap start."""
    frames = position - MIN_CD_LBA
    return bytes((frames // 4500, frames // 75 % 60, frames % 75))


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
        cdb = read_cd_command(
            position,
            amount,
            sector_type=CD_DA,
            main_channel=0x12 if c2 else 0x10,
            subchannel=0,
        )
        capacity = amount * stride
        data = command(cdb, capacity, cancel)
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
