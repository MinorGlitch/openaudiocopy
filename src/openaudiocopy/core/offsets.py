"""Sample offsets for reading and writing, in EAC's conventions.

All values are in sample frames (1/44100 s), the unit EAC shows.

- A drive's **read offset** R is the correction applied when reading: a
  positive one reads later samples.
- A writer's **write offset** W is where it puts the audio on the disc: a
  positive one puts it late. A burn therefore moves the audio by -W.
- The **combined read/write offset** C = R + W. Read back with C, a disc the
  writer burned with no write offset returns the audio exactly. EAC's combined
  mode reads with C and burns with no write offset, so a copy made on one drive
  needs only that one value.
- EAC's **offset test CD**, burned with write offset B by a writer whose write
  offset is W and read by a drive whose read offset is R, measures R + W - B.
  Burned with no write offset it measures the combined offset; burned with the
  writer's correct write offset, the reader's own read offset.
"""

from dataclasses import dataclass
from enum import StrEnum


class OffsetMode(StrEnum):
    """Drive Options' choice between a read offset and the combined offset."""

    READ = "read"
    COMBINED = "combined"


def combined_offset(read: int, write: int) -> int:
    return read + write


def write_offset(combined: int, read: int) -> int:
    """The writer's write offset from a combined offset and the read offset."""
    return combined - read


def burn_delay(write: int) -> int:
    """Samples a burn moves the audio later: the write offset cancelled."""
    return -write


def offset_cd_measurement(read: int, write: int, burned_with: int) -> int:
    """What a reader measures on an offset test CD."""
    return read + write - burned_with


@dataclass(frozen=True, slots=True)
class Corrections:
    """The offsets a drive reads and burns with."""

    read: int
    write: int


def corrections(
    mode: OffsetMode, *, read: int, write: int, combined: int
) -> Corrections:
    """In combined mode the combined offset is the read correction and burns
    add no write offset, as in EAC; otherwise each offset is used as it is."""
    if mode == OffsetMode.COMBINED:
        return Corrections(read=combined, write=0)
    return Corrections(read=read, write=write)


class OffsetCdMeaning(StrEnum):
    """What an offset test CD's measurement is."""

    # How the disc was burned is not known: EAC takes it as the read offset.
    UNKNOWN = "unknown"
    # Burned with a write offset, taken to be the writer's correct one.
    READ_OFFSET = "read offset"
    # Burned with no write offset on this drive.
    COMBINED = "combined"


@dataclass(frozen=True, slots=True)
class OffsetCdReading:
    measured: int
    meaning: OffsetCdMeaning
    # The drive's read offset, when the measurement is it.
    read: int | None = None
    # The combined offset, when the measurement is it.
    combined: int | None = None
    # The drive's write offset, when the measurement and the known read
    # offset give it.
    write: int | None = None


def read_offset_cd(
    measured: int, *, burned_with: int | None, read: int | None
) -> OffsetCdReading:
    """What a test CD measured on the drive that burned it tells.

    burned_with is the write offset the burn used, when known; read is the
    drive's read offset, when known from elsewhere.
    """
    if burned_with is None:
        return OffsetCdReading(measured, OffsetCdMeaning.UNKNOWN)
    if burned_with != 0:
        return OffsetCdReading(measured, OffsetCdMeaning.READ_OFFSET, read=measured)
    write = None if read is None else write_offset(measured, read)
    return OffsetCdReading(
        measured, OffsetCdMeaning.COMBINED, combined=measured, write=write
    )
