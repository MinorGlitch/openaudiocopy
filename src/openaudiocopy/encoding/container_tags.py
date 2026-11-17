"""Shared metadata preparation for codecs with M4A or Ogg containers."""

from collections import Counter
from pathlib import Path

from openaudiocopy.audiofiles.tagging import mp4, opus
from openaudiocopy.audiofiles.tagging.model import MAX_METADATA_BYTES
from openaudiocopy.core.models.encoding import AudioPicture, AudioTags
from openaudiocopy.core.tagging.model import FieldEdit, TagEdit

from .id3 import grouped_tags
from .input import EncoderMetadata
from .process import EncoderError


def audio_tags(metadata: EncoderMetadata) -> AudioTags:
    return AudioTags(
        metadata.values,
        tuple(AudioPicture(p.data, p.role, p.description) for p in metadata.pictures),
    )


def validate(metadata: EncoderMetadata, *, alac: bool) -> None:
    adapter = mp4 if alac else opus
    adapter.validate(audio_tags(metadata))


def write(path: Path, metadata: EncoderMetadata) -> None:
    tags = audio_tags(metadata)
    groups = grouped_tags(tags.values)
    edit = TagEdit(
        tuple(FieldEdit(name, tuple(values)) for name, values in groups.items()),
        tags.pictures,
    )
    adapter = mp4 if path.suffix.lower() == ".m4a" else opus
    adapter.update(path, edit, replace_all=True)
    verify(path, metadata)


def verify(path: Path, metadata: EncoderMetadata) -> None:
    adapter = mp4 if path.suffix.lower() == ".m4a" else opus
    actual = adapter.inspect(path)
    expected = audio_tags(metadata)
    if actual.byte_count > MAX_METADATA_BYTES:
        raise EncoderError("Encoded metadata exceeds 32 MiB")
    if grouped_tags(actual.tags.values) != grouped_tags(expected.values) or Counter(
        actual.tags.pictures
    ) != Counter(expected.pictures):
        raise EncoderError("Encoded metadata differs from the output plan")
