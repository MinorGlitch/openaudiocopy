"""Where a disc label's print goes: the disc, its media and label sheets.

All lengths are millimetres. A label sheet's label positions are typical of
common two-label sheets; the per-printer alignment corrects a sheet that
differs a little.
"""

from dataclasses import dataclass
from enum import StrEnum

# A compact disc and its centre hole.
DISC_DIAMETER = 120.0
HOLE_DIAMETER = 15.0
# Paper labels are smaller than the disc, so they cannot overhang its edge.
LABEL_DIAMETER = 117.0


@dataclass(frozen=True, slots=True)
class Media:
    """The printable ring of a disc or label."""

    key: str
    name: str
    outer: float
    inner: float

    def __post_init__(self) -> None:
        if not HOLE_DIAMETER <= self.inner < self.outer <= DISC_DIAMETER:
            raise ValueError("The printable ring must lie on the disc")


MEDIA = (
    Media("hub", "Hub printable, 22 mm", outer=118.0, inner=22.0),
    Media("standard", "Standard, 41 mm", outer=118.0, inner=41.0),
    Media("label", "Paper label, 41 mm", outer=LABEL_DIAMETER, inner=41.0),
)


def media(key: str) -> Media:
    for item in MEDIA:
        if item.key == key:
            return item
    raise ValueError("Unknown printable media")


@dataclass(frozen=True, slots=True)
class SheetLayout:
    """A sheet of round labels: its page and the centre of each label."""

    key: str
    name: str
    page: tuple[float, float]
    centres: tuple[tuple[float, float], ...]
    diameter: float = LABEL_DIAMETER


SHEETS = (
    SheetLayout(
        "a4-2",
        "Label sheet, A4, 2 labels",
        page=(210.0, 297.0),
        centres=((105.0, 74.5), (105.0, 222.5)),
    ),
    SheetLayout(
        "letter-2",
        "Label sheet, Letter, 2 labels",
        page=(215.9, 279.4),
        centres=((107.95, 76.2), (107.95, 203.2)),
    ),
)


def sheet(key: str) -> SheetLayout:
    for item in SHEETS:
        if item.key == key:
            return item
    raise ValueError("Unknown label sheet")


class Target(StrEnum):
    """What a label is printed on."""

    # A printer's CD/DVD tray: the disc lies at the centre of the page the
    # driver offers for it.
    DISC = "disc"
    SHEET = "sheet"
