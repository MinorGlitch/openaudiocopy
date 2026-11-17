"""The FLAC picture block shared by Vorbis comments and M4A freeform fields."""

import base64

from mutagen.flac import Picture

from openaudiocopy.core.models.encoding import AudioPicture
from openaudiocopy.images import inspect_image


def encode_picture(artwork: AudioPicture) -> str:
    info = inspect_image(artwork.data)
    picture = Picture()
    picture.type = artwork.role
    picture.desc = artwork.description
    picture.data = artwork.data
    picture.mime = info.media_type
    picture.width, picture.height = info.width, info.height
    picture.depth, picture.colors = info.depth, info.colors
    return base64.b64encode(picture.write()).decode("ascii")


def decode_picture(value: str) -> AudioPicture:
    try:
        picture = Picture(base64.b64decode(value, validate=True))
        return AudioPicture(picture.data, picture.type, picture.desc)
    except (ValueError, TypeError) as error:
        raise ValueError("Invalid embedded picture metadata") from error
