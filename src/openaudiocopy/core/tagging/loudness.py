"""Invalidate measured gains when edits change playback correction metadata."""

from openaudiocopy.core.loudness.tags import FIELDS
from openaudiocopy.core.models.encoding import AudioTags
from openaudiocopy.core.pcm.emphasis_tags import EMPHASIS_FIELDS

from .model import FieldEdit, TagEdit


def invalidate_changed_emphasis(
    original: AudioTags, edit: TagEdit
) -> tuple[TagEdit, tuple[str, ...]]:
    changed = any(
        field.name in EMPHASIS_FIELDS
        and field.values
        != tuple(v for k, v in original.values if k.upper() == field.name)
        for field in edit.fields
    )
    if not changed:
        return edit, ()

    # A pasted gain cannot establish a measurement of the new playback state.
    # Remove track and album results together; a later scan can replace them.
    values = edit.apply(original).values
    removed = tuple(
        name for name in FIELDS if any(k.upper() == name for k, _ in values)
    )
    if not removed:
        return edit, ()
    fields = tuple(field for field in edit.fields if field.name not in removed)
    fields += tuple(FieldEdit(name, ()) for name in removed)
    return TagEdit(fields, edit.pictures), (
        "ReplayGain values removed because pre-emphasis settings changed. "
        "Rescan loudness before using ReplayGain.",
    )
