"""Prepare codec-independent metadata before handing it to an output adapter."""

from dataclasses import dataclass

from openaudiocopy.core.models.encoding import AudioTags, OutputPreset
from openaudiocopy.core.models.tags import TagValues
from openaudiocopy.images import ImageInfo, inspect_image


@dataclass(frozen=True, slots=True)
class PreparedArtwork:
    data: bytes
    info: ImageInfo
    role: int = 3
    description: str = ""


@dataclass(frozen=True, slots=True)
class EncoderMetadata:
    values: TagValues = ()
    pictures: tuple[PreparedArtwork, ...] = ()
    # A command-line encoder's placeholder values; other encoders ignore them.
    command_fields: tuple[tuple[str, str], ...] = ()


def prepare_metadata(tags: AudioTags, preset: OutputPreset) -> EncoderMetadata:
    pictures = ()
    if preset.embed_cover:
        pictures = tuple(
            PreparedArtwork(
                data=picture.data,
                info=inspect_image(picture.data),
                role=picture.role,
                description=picture.description,
            )
            for picture in tags.pictures
        )
    return EncoderMetadata(
        values=tags.values if preset.write_tags else (),
        pictures=pictures,
    )
