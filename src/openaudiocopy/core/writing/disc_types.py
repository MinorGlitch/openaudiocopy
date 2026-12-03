"""Saved CD-R types: a name for a kind of disc and its measured capacity.

As in EAC, the CD-R Capacity result can be saved under a name of up to 32
characters. A later test of the same kind of disc shows that name and the
saved overburn capacity next to the new measurement.
"""

from collections.abc import Iterable
from dataclasses import dataclass

from .manufacturers import ATIP_TIME
from .model import MAX_SECTORS

MAX_NAME = 32
MAX_MANUFACTURER = 64


def _text(value: str, name: str, limit: int, *, required: bool) -> None:
    if (
        not isinstance(value, str)
        or len(value) > limit
        or (required and not value.strip())
        or any(ord(character) < 32 for character in value)
    ):
        raise ValueError(f"Invalid disc type {name}")


@dataclass(frozen=True, slots=True)
class DiscType:
    name: str
    manufacturer: str
    # Sectors.
    nominal: int
    overburn: int
    # The ATIP lead-in start that identifies the manufacturer, as MM:SS:FF.
    # Disc types imported from EAC have none.
    atip_lead_in: str = ""

    def __post_init__(self) -> None:
        _text(self.name, "name", MAX_NAME, required=True)
        _text(self.manufacturer, "manufacturer", MAX_MANUFACTURER, required=False)
        for value in (self.nominal, self.overburn):
            if type(value) is not int or not 0 < value <= MAX_SECTORS:
                raise ValueError("Invalid disc type capacity")
        if self.atip_lead_in and ATIP_TIME.fullmatch(self.atip_lead_in) is None:
            raise ValueError("Invalid disc type lead-in")

    def describes(self, nominal: int, atip_lead_in: str, manufacturer: str) -> bool:
        """Whether this saved type is the inserted kind of disc.

        Types saved by OAC match on the lead-in and nominal capacity. Types
        imported from EAC have no lead-in and match on the manufacturer's name.
        """
        if self.nominal != nominal:
            return False
        if self.atip_lead_in:
            return self.atip_lead_in == atip_lead_in
        return bool(manufacturer) and (
            self.manufacturer.casefold() == manufacturer.casefold()
        )


def find_disc_type(
    types: Iterable[DiscType], nominal: int, atip_lead_in: str, manufacturer: str
) -> DiscType | None:
    """The saved type for a disc; the most recently saved wins, as in EAC."""
    found = None
    for disc_type in types:
        if disc_type.describes(nominal, atip_lead_in, manufacturer):
            found = disc_type
    return found


def save_disc_type(
    types: tuple[DiscType, ...], saved: DiscType
) -> tuple[DiscType, ...]:
    """Replace the types this disc matches with the new one, or add it."""
    matching = [
        disc_type
        for disc_type in types
        if disc_type.describes(saved.nominal, saved.atip_lead_in, saved.manufacturer)
    ]
    if not matching:
        return (*types, saved)
    return tuple(saved if disc_type in matching else disc_type for disc_type in types)


def merge_disc_types(
    types: tuple[DiscType, ...], imported: Iterable[DiscType]
) -> tuple[DiscType, ...]:
    """Add imported types, leaving out exact duplicates."""
    merged = list(types)
    for disc_type in imported:
        if disc_type not in merged:
            merged.append(disc_type)
    return tuple(merged)
