"""Validate image size before decoding artwork for preview or embedding."""

from openaudiocopy.images import inspect_image
from openaudiocopy.library.model import Artwork

MAX_ARTWORK_BYTES = 16 * 1024 * 1024


def inspect_artwork(data: bytes, *, role: str = "front") -> Artwork:
    if len(data) > MAX_ARTWORK_BYTES:
        raise ValueError("Cover artwork must contain at most 16 MiB")
    info = inspect_image(data)
    if info.media_type not in ("image/jpeg", "image/png"):
        raise ValueError("Choose JPEG or PNG cover artwork")
    return Artwork(data=data, media_type=info.media_type, role=role)
