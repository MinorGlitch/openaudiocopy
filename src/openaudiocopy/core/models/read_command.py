"""The command a drive is asked to read audio with, as EAC's Drive Options choose it.

EAC offers a list of read commands per drive. Every drive made since the late
1990s reads audio with MMC's READ CD. The other choices serve older drives:
READ(10) after switching the drive to audio blocks, and the vendor commands
D4, D5 and D8 of NEC, Matsushita, Plextor and Sony era drives.
"""

from dataclasses import dataclass
from enum import StrEnum


class ReadMethod(StrEnum):
    """One exact form of audio read a drive can be sent."""

    # READ CD with the expected sector type CD-DA or any, returning the user
    # data only or the whole sector. EAC numbers them MMC 1 to 4.
    MMC_1 = "mmc-1"
    MMC_2 = "mmc-2"
    MMC_3 = "mmc-3"
    MMC_4 = "mmc-4"
    # READ(10) in the drive's present block mode.
    READ_10 = "read-10"
    # READ(10) after MODE SELECT switches the drive to 2352-byte audio blocks.
    # The three forms choose the density code differently for older drives.
    DENSITY_1 = "density-1"
    DENSITY_2 = "density-2"
    DENSITY_3 = "density-3"
    D8 = "d8"
    D4_10 = "d4-10"
    D4_12 = "d4-12"
    D5 = "d5"

    @property
    def read_cd(self) -> bool:
        """Whether the method is MMC's READ CD, which has an MSF form."""
        return self in MMC_METHODS

    @property
    def density(self) -> bool:
        """Whether the method switches the drive's block mode first."""
        return self in DENSITY_METHODS

    @property
    def vendor(self) -> bool:
        """Whether the method is a vendor command outside MMC."""
        return self in VENDOR_METHODS

    @property
    def label(self) -> str:
        return METHOD_LABELS[self]


MMC_METHODS = (ReadMethod.MMC_1, ReadMethod.MMC_2, ReadMethod.MMC_3, ReadMethod.MMC_4)
DENSITY_METHODS = (ReadMethod.DENSITY_1, ReadMethod.DENSITY_2, ReadMethod.DENSITY_3)
VENDOR_METHODS = (ReadMethod.D8, ReadMethod.D4_10, ReadMethod.D4_12, ReadMethod.D5)

METHOD_LABELS = {
    ReadMethod.MMC_1: "MMC 1",
    ReadMethod.MMC_2: "MMC 2",
    ReadMethod.MMC_3: "MMC 3",
    ReadMethod.MMC_4: "MMC 4",
    ReadMethod.READ_10: "Read10",
    ReadMethod.DENSITY_1: "Density",
    ReadMethod.DENSITY_2: "Density",
    ReadMethod.DENSITY_3: "Density",
    ReadMethod.D8: "D8",
    ReadMethod.D4_10: "D4 1",
    ReadMethod.D4_12: "D4 2",
    ReadMethod.D5: "D5",
}

# What OAC uses when nothing else is chosen or detected: READ CD for CD-DA
# sectors, user data only, which every MMC drive reads.
DEFAULT_METHOD = ReadMethod.MMC_1


class ReadCommand(StrEnum):
    """The Drive read command choice, in EAC's list order."""

    AUTODETECT = "autodetect"
    MMC = "mmc"
    READ_10 = "read-10"
    DENSITY = "density"
    D8 = "d8"
    D5 = "d5"
    D4 = "d4"
    MMC_1 = "mmc-1"
    MMC_2 = "mmc-2"
    MMC_3 = "mmc-3"
    MMC_4 = "mmc-4"
    D4_1 = "d4-1"
    D4_2 = "d4-2"

    @property
    def label(self) -> str:
        return COMMAND_LABELS[self]

    def candidates(self, *, vendor: bool) -> tuple[ReadMethod, ...]:
        """The methods this choice may use, in the order they are tried.

        Autodetect tries the standard commands first and the vendor commands
        last, and only when vendor commands are allowed: a vendor opcode can
        mean something else to another maker's drive. D4 comes before D8,
        because a 12-byte D8 is known to hang some NEC drives that expect D4.
        """
        methods = COMMAND_METHODS[self]
        if self == ReadCommand.AUTODETECT and not vendor:
            return tuple(method for method in methods if not method.vendor)
        return methods


COMMAND_LABELS = {
    ReadCommand.AUTODETECT: "Autodetect read command",
    ReadCommand.MMC: "Read command MMC",
    ReadCommand.READ_10: "Read command Read10",
    ReadCommand.DENSITY: "Read command Density",
    ReadCommand.D8: "Read command D8",
    ReadCommand.D5: "Read command D5",
    ReadCommand.D4: "Read command D4",
    ReadCommand.MMC_1: "Read command MMC 1",
    ReadCommand.MMC_2: "Read command MMC 2",
    ReadCommand.MMC_3: "Read command MMC 3",
    ReadCommand.MMC_4: "Read command MMC 4",
    ReadCommand.D4_1: "Read command D4 1",
    ReadCommand.D4_2: "Read command D4 2",
}

COMMAND_METHODS = {
    ReadCommand.AUTODETECT: (
        *MMC_METHODS,
        ReadMethod.READ_10,
        *DENSITY_METHODS,
        ReadMethod.D4_10,
        ReadMethod.D4_12,
        ReadMethod.D5,
        ReadMethod.D8,
    ),
    ReadCommand.MMC: MMC_METHODS,
    ReadCommand.READ_10: (ReadMethod.READ_10,),
    ReadCommand.DENSITY: DENSITY_METHODS,
    ReadCommand.D8: (ReadMethod.D8,),
    ReadCommand.D5: (ReadMethod.D5,),
    ReadCommand.D4: (ReadMethod.D4_10, ReadMethod.D4_12),
    ReadCommand.MMC_1: (ReadMethod.MMC_1,),
    ReadCommand.MMC_2: (ReadMethod.MMC_2,),
    ReadCommand.MMC_3: (ReadMethod.MMC_3,),
    ReadCommand.MMC_4: (ReadMethod.MMC_4,),
    ReadCommand.D4_1: (ReadMethod.D4_10,),
    ReadCommand.D4_2: (ReadMethod.D4_12,),
}

# EAC saves the choice as its position in this list.
EAC_COMMAND_ORDER = tuple(ReadCommand)


@dataclass(frozen=True, slots=True)
class AudioReading:
    """How one drive's audio is read: the method, and EAC's two layout fixes.

    Some older drives return each 16-bit sample with its bytes swapped, or the
    right channel first. EAC's Big Endian and Swap channels undo that.
    """

    method: ReadMethod = DEFAULT_METHOD
    big_endian: bool = False
    swap_channels: bool = False
    # A vendor command that reads past the lead-out where the method cannot.
    lead_out_method: ReadMethod | None = None


def chosen_method(command: ReadCommand, detected: ReadMethod | None) -> ReadMethod:
    """The method a drive reads with, from its Drive read command choice.

    A single command is used as chosen. Autodetect and the grouped choices
    (MMC, Density, D4) use the method detection found, when it belongs to the
    choice, and otherwise the choice's first method; Autodetect then falls back
    to READ CD, which every MMC drive reads.
    """
    methods = COMMAND_METHODS[command]
    if len(methods) == 1:
        return methods[0]
    if detected is not None and detected in methods:
        return detected
    if command == ReadCommand.AUTODETECT:
        return DEFAULT_METHOD
    return methods[0]


def command_for(method: ReadMethod) -> ReadCommand:
    """The Drive read command choice that selects a detected method, as EAC
    shows Autodetect's result; the three Density forms share one choice."""
    if method.density:
        return ReadCommand.DENSITY
    return {
        ReadMethod.MMC_1: ReadCommand.MMC_1,
        ReadMethod.MMC_2: ReadCommand.MMC_2,
        ReadMethod.MMC_3: ReadCommand.MMC_3,
        ReadMethod.MMC_4: ReadCommand.MMC_4,
        ReadMethod.READ_10: ReadCommand.READ_10,
        ReadMethod.D8: ReadCommand.D8,
        ReadMethod.D4_10: ReadCommand.D4_1,
        ReadMethod.D4_12: ReadCommand.D4_2,
        ReadMethod.D5: ReadCommand.D5,
    }[method]
