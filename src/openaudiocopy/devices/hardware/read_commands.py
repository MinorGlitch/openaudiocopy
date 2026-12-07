"""Command bytes for every audio read method, and the block-mode switch of Density.

Each method reads 2352-byte audio sectors. Only READ CD can also return C2
error pointers, and only READ CD has an MSF form, which many drives need for
the first track's pregap before sector zero. The other commands carry the
address as a 32-bit two's-complement block number, as EAC sends them.
"""

from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode
from openaudiocopy.core.layout.edges import MIN_CD_LBA
from openaudiocopy.core.models.read_command import ReadMethod

# Expected sector types of READ CD and READ CD MSF.
ANY_SECTOR = 0
CD_DA = 1
# READ CD main-channel selections: user data only, or sync, header, user data
# and EDC/ECC. Adding 0x02 also returns the 294-byte C2 error pointers.
USER_DATA = 0x10
WHOLE_SECTOR = 0xF8
C2_POINTERS = 0x02

READ_CD = 0xBE
READ_CD_MSF = 0xB9
READ_10 = 0x28
MODE_SENSE_10 = 0x5A
MODE_SELECT_10 = 0x55

# Opcodes that read audio, for transports that give reads a longer timeout.
AUDIO_READ_OPCODES = (READ_CD, READ_CD_MSF, READ_10, 0xD8, 0xD4, 0xD5)

_READ_CD_FIELDS = {
    ReadMethod.MMC_1: (CD_DA, USER_DATA),
    ReadMethod.MMC_2: (ANY_SECTOR, USER_DATA),
    ReadMethod.MMC_3: (CD_DA, WHOLE_SECTOR),
    ReadMethod.MMC_4: (ANY_SECTOR, WHOLE_SECTOR),
}


class Addressing(Enum):
    """How READ CD names its first sector."""

    LBA = "lba"
    MSF = "msf"


@dataclass(frozen=True, slots=True)
class EdgeForms:
    """The READ CD form a drive last answered at each edge; None until it has.

    `from_zero` covers edge reads from sector zero on, which are those past
    the lead-out.
    """

    before_zero: Addressing | None = None
    from_zero: Addressing | None = None


def read_cd_command(
    position: int,
    amount: int,
    *,
    sector_type: int,
    main_channel: int,
    subchannel: int,
    addressing: Addressing | None = None,
) -> bytes:
    """READ CD, or READ CD MSF.

    Without a choice, positions before zero use MSF, as drives that refuse a
    negative READ CD address still read the first track's pregap as 00:00:00
    to 00:01:74. A chunk never crosses zero, so one command uses one form.
    """
    if addressing is None:
        addressing = Addressing.MSF if position < 0 else Addressing.LBA

    cdb = bytearray(12)
    cdb[1] = sector_type << 2
    cdb[9], cdb[10] = main_channel, subchannel
    if addressing == Addressing.LBA:
        cdb[0] = READ_CD
        cdb[2:6] = _block(position)
        cdb[6:9] = amount.to_bytes(3, "big")
    else:
        cdb[0] = READ_CD_MSF
        cdb[3:6] = msf(position)
        cdb[6:9] = msf(position + amount)
    return bytes(cdb)


def msf(position: int) -> bytes:
    """Minute, second and frame of an address, counted from the pregap start."""
    frames = position - MIN_CD_LBA
    if not 0 <= frames < 100 * 4500:
        raise DeviceError(DeviceErrorCode.OUT_OF_RANGE, "The address has no MSF form")
    return bytes((frames // 4500, frames // 75 % 60, frames % 75))


def audio_command(
    method: ReadMethod,
    position: int,
    amount: int,
    *,
    c2: bool = False,
    addressing: Addressing | None = None,
) -> bytes:
    """The command that reads audio sectors with one method."""
    if c2 and not method.read_cd:
        raise DeviceError(
            DeviceErrorCode.UNSUPPORTED,
            f"Read command {method.label} cannot return C2 error pointers",
        )
    if method.read_cd:
        sector_type, main_channel = _READ_CD_FIELDS[method]
        if c2:
            main_channel |= C2_POINTERS
        return read_cd_command(
            position,
            amount,
            sector_type=sector_type,
            main_channel=main_channel,
            subchannel=0,
            addressing=addressing,
        )

    if not 1 <= amount <= 255:
        raise DeviceError(
            DeviceErrorCode.OUT_OF_RANGE, "Invalid native CD sector range"
        )
    if method == ReadMethod.READ_10 or method.density:
        return _ten_byte(READ_10, position, amount)
    if method == ReadMethod.D4_10:
        return _ten_byte(0xD4, position, amount)
    if method == ReadMethod.D5:
        return _ten_byte(0xD5, position, amount)
    if method == ReadMethod.D4_12:
        return _twelve_byte(0xD4, position, amount)
    return _twelve_byte(0xD8, position, amount)


def _ten_byte(opcode: int, position: int, amount: int) -> bytes:
    """READ(10), D4 and D5: the count in bytes 7 and 8."""
    cdb = bytearray(10)
    cdb[0] = opcode
    cdb[2:6] = _block(position)
    cdb[7:9] = amount.to_bytes(2, "big")
    return bytes(cdb)


def _twelve_byte(opcode: int, position: int, amount: int) -> bytes:
    """The 12-byte D4 and D8: the count in bytes 6 to 9."""
    cdb = bytearray(12)
    cdb[0] = opcode
    cdb[2:6] = _block(position)
    cdb[6:10] = amount.to_bytes(4, "big")
    return bytes(cdb)


def _block(position: int) -> bytes:
    """A block address as the low 32 bits, negative ones in two's complement."""
    return (position & 0xFFFFFFFF).to_bytes(4, "big")


# Density: the drive's block mode before and after the switch to audio.


@dataclass(frozen=True, slots=True)
class BlockMode:
    density: int
    block_length: int


# MODE SENSE pages EAC asks in turn for the block descriptor.
MODE_PAGES = (0x0D, 0x01, 0x0E, 0x23)
# Mode parameter header (8 bytes) and one block descriptor (8 bytes).
MODE_DATA_BYTES = 16
AUDIO_BLOCK_BYTES = 2352


def mode_sense_command(page: int) -> bytes:
    cdb = bytearray(10)
    cdb[0] = MODE_SENSE_10
    cdb[2] = page
    cdb[7:9] = MODE_DATA_BYTES.to_bytes(2, "big")
    return bytes(cdb)


def block_mode(data: bytes) -> BlockMode:
    """The density and block length in a MODE SENSE(10) reply."""
    if len(data) < MODE_DATA_BYTES or int.from_bytes(data[6:8], "big") < 8:
        raise DeviceError(
            DeviceErrorCode.INVALID_RESPONSE, "The drive returned no block descriptor"
        )
    return BlockMode(data[8], int.from_bytes(data[13:16], "big"))


def audio_density(method: ReadMethod, current: int) -> int:
    """The density code each Density method asks for 2352-byte audio blocks.

    A vendor density above 127 becomes 0x82; the low standard codes become 4,
    0 or 0x82 for the three methods; other codes stay as the drive set them.
    """
    if current >= 128:
        return 0x82
    if current <= 6:
        return {
            ReadMethod.DENSITY_1: 0x04,
            ReadMethod.DENSITY_2: 0x00,
            ReadMethod.DENSITY_3: 0x82,
        }[method]
    return current


def mode_select(mode: BlockMode) -> tuple[bytes, bytes]:
    """MODE SELECT(10) and its parameter list for one block mode."""
    parameters = bytearray(MODE_DATA_BYTES)
    parameters[7] = 8
    parameters[8] = mode.density
    parameters[13:16] = mode.block_length.to_bytes(3, "big")
    cdb = bytearray(10)
    cdb[0] = MODE_SELECT_10
    cdb[1] = 0x10
    cdb[7:9] = MODE_DATA_BYTES.to_bytes(2, "big")
    return bytes(cdb), bytes(parameters)


ReadData = Callable[[bytes, int, CancellationToken], bytes]
WriteData = Callable[[bytes, bytes, CancellationToken], None]


def enter_audio_blocks(
    read: ReadData, write: WriteData, method: ReadMethod, cancel: CancellationToken
) -> BlockMode:
    """Switch the drive to 2352-byte audio blocks, returning its former mode."""
    former = None
    for page in MODE_PAGES:
        try:
            former = block_mode(read(mode_sense_command(page), MODE_DATA_BYTES, cancel))
        except DeviceError as error:
            if error.code not in (
                DeviceErrorCode.UNSUPPORTED,
                DeviceErrorCode.INVALID_RESPONSE,
            ):
                raise
            continue
        break
    if former is None:
        raise DeviceError(
            DeviceErrorCode.UNSUPPORTED, "The drive reports no block mode to change"
        )

    audio = BlockMode(audio_density(method, former.density), AUDIO_BLOCK_BYTES)
    write(*mode_select(audio), cancel)
    return former


def restore_blocks(
    write: WriteData, former: BlockMode, cancel: CancellationToken
) -> None:
    """Put back the block mode the drive had before the switch to audio."""
    write(*mode_select(former), cancel)
