"""Full CTDB recovery syndromes, in coefficient-major little-endian word order."""

import hashlib
import sys
from array import array
from dataclasses import dataclass, field

from openaudiocopy.core.verification.ctdb.disc import STRIDE_FRAMES
from openaudiocopy.core.verification.ctdb.model import CTDBEntry

LANES = STRIDE_FRAMES * 2
MAX_RECOVERY_BYTES = LANES * 256 * 2


@dataclass(frozen=True, slots=True)
class RecoveryRecord:
    entry: CTDBEntry
    planes: tuple[bytes, ...]
    source_sha256: str
    # Every word lane's syndromes, transposed once from the coefficient planes.
    columns: tuple[tuple[int, ...], ...] = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        words = []
        for plane in self.planes:
            values = array("H", plane)
            if sys.byteorder == "big":
                values.byteswap()
            words.append(values)
        object.__setattr__(self, "columns", tuple(zip(*words, strict=True)))

    def column(self, lane: int) -> tuple[int, ...]:
        return self.columns[lane]


def parse_recovery(data: bytes, entry: CTDBEntry) -> RecoveryRecord:
    count = len(entry.syndrome)
    stored_count = entry.recovery_symbols or count
    if (
        count < 4
        or count % 2
        or stored_count < count
        or len(data) != LANES * stored_count * 2
        or len(data) > MAX_RECOVERY_BYTES
    ):
        raise ValueError("CTDB recovery record has an invalid length")
    record = RecoveryRecord(
        entry=entry,
        planes=tuple(
            data[index * LANES * 2 : (index + 1) * LANES * 2] for index in range(count)
        ),
        source_sha256=hashlib.sha256(data).hexdigest(),
    )
    if record.column(0) != entry.syndrome:
        raise ValueError("CTDB recovery record differs from its lookup signature")
    return record
