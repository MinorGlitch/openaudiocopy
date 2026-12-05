"""Where a disc label's print goes: the disc, its media and label sheets.

All lengths are millimetres. Label sheets are templates read from data
files; the per-printer alignment corrects a sheet that differs a little.
"""

import math
from dataclasses import dataclass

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
)


def media(key: str) -> Media:
    for item in MEDIA:
        if item.key == key:
            return item
    raise ValueError("Unknown printable media")


@dataclass(frozen=True, slots=True)
class SheetLayout:
    """A sheet of round labels: its page, its labels and where each lies.

    Sheet layouts are templates read from data files; see `templates`.
    """

    key: str
    name: str
    page: tuple[float, float]
    centres: tuple[tuple[float, float], ...]
    diameter: float = LABEL_DIAMETER
    # The label's own centre hole, which can be larger than the disc's.
    hole: float = 41.0
    # The products the layout fits, such as "HERMA 4460".
    products: tuple[str, ...] = ()
    # Where the measurements come from.
    source: str = ""

    def __post_init__(self) -> None:
        width, height = self.page
        if not (50 <= width <= 500 and 50 <= height <= 500):
            raise ValueError("The page must be between 50 and 500 mm each way")
        if not 40 <= self.diameter <= DISC_DIAMETER:
            raise ValueError("A label must be between 40 and 120 mm across")
        if not HOLE_DIAMETER <= self.hole <= self.diameter - 20:
            raise ValueError("The label's hole must fit the disc and leave a ring")
        if not 1 <= len(self.centres) <= 16:
            raise ValueError("A sheet holds between 1 and 16 labels")

        radius = self.diameter / 2
        for x, y in self.centres:
            if not (radius <= x <= width - radius and radius <= y <= height - radius):
                raise ValueError("Every label must lie on the page")
        for index, (x, y) in enumerate(self.centres):
            for other_x, other_y in self.centres[index + 1 :]:
                if math.hypot(x - other_x, y - other_y) < self.diameter:
                    raise ValueError("Labels on a sheet must not overlap")

    @property
    def media(self) -> Media:
        """The printable ring: the whole label round its hole."""
        return Media(
            f"sheet:{self.key}",
            f"Paper label, Ø {self.diameter:g} mm",
            outer=self.diameter,
            inner=self.hole,
        )
