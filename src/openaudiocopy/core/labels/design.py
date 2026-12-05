"""How an image is laid out on a disc label."""

import re
from dataclasses import dataclass, field

from .geometry import DISC_DIAMETER, Media, media

# Where trial and error ends: beyond this an image is either a speck or a
# few pixels across the whole disc.
MIN_ZOOM, MAX_ZOOM = 0.2, 8.0


@dataclass(frozen=True, slots=True)
class SourceCircle:
    """The disc found in a photo of one: its centre in fractions of the
    image's width and height, its radius in fractions of its width."""

    x: float
    y: float
    radius: float

    def __post_init__(self) -> None:
        if not (0 < self.radius <= 1 and 0 <= self.x <= 1 and 0 <= self.y <= 1):
            raise ValueError("The disc must lie in the photo")


@dataclass(frozen=True, slots=True)
class LabelDesign:
    """An image's place on the disc, its colours and the text around it.

    At zoom 1 the image's shorter side spans the disc, or the disc found in a
    photo spans it. `pan` moves the image across the disc, in millimetres.
    """

    media: Media = field(default_factory=lambda: media("hub"))
    zoom: float = 1.0
    pan: tuple[float, float] = (0.0, 0.0)
    rotation: float = 0.0
    source: SourceCircle | None = None
    # What the printable ring shows where the image does not reach.
    background: str = "#ffffff"
    brightness: int = 0
    contrast: int = 0
    saturation: int = 0
    # Set round the top of the disc, along its printable edge.
    text: str = ""
    text_colour: str = "#ffffff"
    font_family: str = "Sans Serif"
    # The height of the text's capitals, in millimetres.
    font_size: float = 4.0

    def __post_init__(self) -> None:
        if not MIN_ZOOM <= self.zoom <= MAX_ZOOM:
            raise ValueError("Zoom is out of range")
        if any(abs(value) > DISC_DIAMETER for value in self.pan):
            raise ValueError("The image would leave the disc")
        if not -180 <= self.rotation <= 180:
            raise ValueError("Rotation is out of range")
        for colour in (self.background, self.text_colour):
            if not re.fullmatch(r"#[0-9a-fA-F]{6}", colour):
                raise ValueError("Invalid colour")
        for value in (self.brightness, self.contrast, self.saturation):
            if not -100 <= value <= 100:
                raise ValueError("Colour adjustments run from -100 to 100")
        if not 1.0 <= self.font_size <= 12.0:
            raise ValueError("Text size runs from 1 to 12 mm")
        if len(self.text) > 200:
            raise ValueError("The text is too long for the disc's edge")

    @property
    def image_span(self) -> float:
        """The millimetres the image's reference length spans on the disc."""
        return DISC_DIAMETER * self.zoom
