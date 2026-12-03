"""Select the metadata container without involving codec execution."""

from dataclasses import replace
from pathlib import Path

from openaudiocopy.core.models.id3 import DEFAULT_ID3, Id3Settings
from openaudiocopy.core.tagging.loudness import invalidate_changed_emphasis
from openaudiocopy.core.tagging.model import TagEdit

from . import flac, id3, mp4, opus
from .model import (
    MAX_METADATA_BYTES,
    ContainerTags,
    ContainerUpdate,
    FileTags,
    PrefixTags,
    PrefixUpdate,
    PreparedTags,
)


def inspect_tags(path: Path) -> FileTags:
    if path.suffix.lower() == ".flac":
        return flac.inspect(path)
    if path.suffix.lower() == ".mp3":
        return id3.inspect(path)
    if path.suffix.lower() == ".m4a":
        return mp4.inspect(path)
    if path.suffix.lower() == ".opus":
        return opus.inspect(path)
    raise ValueError("Choose FLAC, MP3, ALAC or Opus files for tag editing")


def prepare_tags(
    path: Path,
    destination: Path,
    original: FileTags,
    edit: TagEdit,
    id3_settings: Id3Settings = DEFAULT_ID3,
) -> PreparedTags:
    edit, warnings = invalidate_changed_emphasis(original.tags, edit)
    expected = edit.apply(original.tags)
    if path.suffix.lower() == ".flac":
        assert isinstance(original, PrefixTags)
        prefix = flac.update(original, edit)
        relocated, links = flac.relocate_artwork(prefix, path, destination)
        pictures = tuple(
            replace(picture, data=links[index]) if index in links else picture
            for index, picture in enumerate(expected.pictures)
        )
        if relocated != prefix:
            warnings += ("Relative artwork links updated for the new location.",)
        return PrefixUpdate(relocated, replace(expected, pictures=pictures), warnings)
    if path.suffix.lower() == ".mp3":
        assert isinstance(original, PrefixTags)
        prefix, readable, notes = id3.update(original, edit, id3_settings)
        return PrefixUpdate(prefix, readable, warnings + notes)
    if path.suffix.lower() in (".m4a", ".opus"):
        assert isinstance(original, ContainerTags)
        adapter = mp4 if path.suffix.lower() == ".m4a" else opus
        adapter.validate(expected)
        size = adapter.prepared_size(path, edit)
        if size > MAX_METADATA_BYTES:
            raise ValueError("Prepared container metadata exceeds 32 MiB")
        return ContainerUpdate(edit, expected, size, warnings)
    raise ValueError("Unsupported tag container")
