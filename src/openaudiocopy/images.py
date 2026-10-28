"""Bounded image inspection shared by artwork selection and output adapters."""

import io
from dataclasses import dataclass

from PIL import Image, UnidentifiedImageError

MAX_IMAGE_BYTES = 32 * 1024 * 1024
MAX_IMAGE_PIXELS = 25_000_000
IMAGE_TYPES = {
    "JPEG": "image/jpeg",
    "PNG": "image/png",
    "BMP": "image/bmp",
    "GIF": "image/gif",
    "WEBP": "image/webp",
}


@dataclass(frozen=True, slots=True)
class ImageInfo:
    media_type: str
    width: int
    height: int
    depth: int
    colors: int


def _depth(data: bytes, picture: Image.Image) -> int:
    if picture.format == "BMP":
        header_size = int.from_bytes(data[14:18], "little")
        position = 24 if header_size == 12 else 28
        return int.from_bytes(data[position : position + 2], "little")
    if picture.format == "PNG":
        if data[25] == 3:
            return 24  # Palette entries contain RGB colors, not index samples.
        channels = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}[data[25]]
        return data[24] * channels
    if picture.format == "GIF":
        return 24
    return 8 * len(picture.getbands())


def inspect_image(data: bytes) -> ImageInfo:
    if not data or len(data) > MAX_IMAGE_BYTES:
        raise ValueError("Cover artwork must contain at most 32 MiB")
    try:
        with Image.open(io.BytesIO(data)) as picture:
            if picture.format not in IMAGE_TYPES:
                raise ValueError("Unsupported cover artwork format")
            media_type = IMAGE_TYPES[picture.format]
            if picture.width * picture.height > MAX_IMAGE_PIXELS:
                raise ValueError("Cover artwork dimensions exceed the limit")
            picture.verify()
        with Image.open(io.BytesIO(data)) as picture:
            picture.load()
            palette = picture.getpalette()
            depth = _depth(data, picture)
            colors = len(palette) // 3 if palette is not None else 0
            if picture.format == "BMP" and depth <= 8:
                # Pillow can expose an indexed grayscale BMP as mode L or 1,
                # without a palette. Retain its declared palette size.
                header_size = int.from_bytes(data[14:18], "little")
                declared = (
                    int.from_bytes(data[46:50], "little") if header_size >= 40 else 0
                )
                colors = declared or (1 << depth)
            info = ImageInfo(
                media_type=media_type,
                width=picture.width,
                height=picture.height,
                depth=depth,
                colors=colors,
            )
    except (
        OSError,
        UnidentifiedImageError,
        Image.DecompressionBombError,
        SyntaxError,
    ) as error:
        raise ValueError("Invalid cover artwork") from error
    return info
