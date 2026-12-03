"""Saved CD-R types on this computer, and EAC's CDRTYPES.DAT for importing."""

import json
import struct
from dataclasses import asdict, dataclass
from pathlib import Path

from openaudiocopy.core.writing.disc_types import DiscType
from openaudiocopy.persistence.documents import document_header, require_document
from openaudiocopy.preferences.commit import save_group

MAX_BYTES = 1024 * 1024
FIELDS = {"name", "manufacturer", "nominal", "overburn", "atip_lead_in"}

# EAC keeps one fixed-size record per saved type: the name and manufacturer
# as 64 UTF-16 code units each, then nominal capacity, overburn capacity and
# EAC's own manufacturer number as little-endian 32-bit integers.
EAC_RECORD = struct.Struct("<128s128siii")
EAC_MAX_RECORDS = 4096


class DiscTypeStore:
    """The disc types saved from CD-R Capacity results."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def load(self) -> tuple[DiscType, ...]:
        """The saved types; raises ValueError when the file cannot be read."""
        try:
            with self.path.open("rb") as source:
                data = source.read(MAX_BYTES + 1)
        except FileNotFoundError:
            return ()
        if len(data) > MAX_BYTES:
            raise ValueError("The saved disc types exceed their size limit")
        try:
            document = json.loads(data)
            require_document(document, "cdr-types", fields={"types"})
            records = document["types"]
            if not isinstance(records, list):
                raise ValueError("Invalid saved disc types")
            types = []
            for record in records:
                if not isinstance(record, dict) or set(record) != FIELDS:
                    raise ValueError("Invalid saved disc type")
                types.append(DiscType(**record))
            return tuple(types)
        except (json.JSONDecodeError, UnicodeError, TypeError) as error:
            raise ValueError("The saved disc types could not be read") from error

    def save(self, types: tuple[DiscType, ...]) -> None:
        document = {
            **document_header("cdr-types"),
            "types": [asdict(disc_type) for disc_type in types],
        }
        data = json.dumps(document, ensure_ascii=False, indent=1).encode()
        if len(data) > MAX_BYTES:
            raise ValueError("The saved disc types exceed their size limit")
        save_group(((self.path, data),))

    def set_aside(self) -> Path:
        """Keep an unreadable file under another name, so saving can continue."""
        aside = self.path.with_name(self.path.stem + ".unreadable.json")
        number = 1
        while aside.exists():
            number += 1
            aside = self.path.with_name(f"{self.path.stem}.unreadable-{number}.json")
        self.path.replace(aside)
        return aside


@dataclass(frozen=True, slots=True)
class EacDiscTypes:
    """Disc types read from EAC's CDRTYPES.DAT, and how many were unusable."""

    types: tuple[DiscType, ...]
    skipped: int


def _eac_text(data: bytes) -> str:
    text = data.decode("utf-16-le", errors="strict")
    return text.split("\0", 1)[0].strip()


def read_eac_disc_types(data: bytes) -> EacDiscTypes:
    """Read EAC's saved CD-R types. EAC's manufacturer number is not kept: its
    meaning is EAC's own, so imported types match on the manufacturer's name."""
    if not data or len(data) % EAC_RECORD.size:
        raise ValueError("This is not an EAC CD-R types file (CDRTYPES.DAT)")
    if len(data) // EAC_RECORD.size > EAC_MAX_RECORDS:
        raise ValueError("The EAC CD-R types file is too large")

    types = []
    skipped = 0
    for fields in EAC_RECORD.iter_unpack(data):
        name, manufacturer, nominal, overburn, _eac_manufacturer = fields
        try:
            disc_type = DiscType(
                name=_eac_text(name),
                manufacturer=_eac_text(manufacturer),
                nominal=nominal,
                overburn=overburn,
            )
        except UnicodeDecodeError, ValueError:
            skipped += 1
            continue
        types.append(disc_type)
    return EacDiscTypes(types=tuple(types), skipped=skipped)
