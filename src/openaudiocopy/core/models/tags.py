"""Ordered, repeated metadata values and their single-line UI projections."""

from collections.abc import Mapping

type TagValues = tuple[tuple[str, str], ...]


def tag_text(values: TagValues, key: str) -> str:
    return "; ".join(value for name, value in values if name == key)


def overlay_tags(base: TagValues, incoming: TagValues) -> TagValues:
    replaced = {key for key, _ in incoming}
    return tuple(pair for pair in base if pair[0] not in replaced) + incoming


def edit_tag_fields(values: TagValues, fields: Mapping[str, str]) -> TagValues:
    """Retain repeated values until their displayed field is explicitly changed."""
    changed = {
        key: value for key, value in fields.items() if tag_text(values, key) != value
    }
    return tuple(pair for pair in values if pair[0] not in changed) + tuple(
        (key, value) for key, value in changed.items() if value
    )
