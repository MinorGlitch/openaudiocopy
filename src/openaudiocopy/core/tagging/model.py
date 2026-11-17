"""An absent change preserves a field; an empty value list removes it."""

from dataclasses import dataclass

from openaudiocopy.core.models.encoding import AudioPicture, AudioTags
from openaudiocopy.core.models.tags import TagValues


@dataclass(frozen=True, slots=True)
class FieldEdit:
    name: str
    values: tuple[str, ...]

    def __post_init__(self) -> None:
        if self.name != self.name.upper():
            raise ValueError("Use uppercase tag names")
        if not isinstance(self.values, tuple):
            raise ValueError("Tag values must be an immutable list")
        AudioTags(
            tuple((self.name, value) for value in self.values) or ((self.name, ""),)
        )


@dataclass(frozen=True, slots=True)
class TagEdit:
    fields: tuple[FieldEdit, ...] = ()
    pictures: tuple[AudioPicture, ...] | None = None

    def __post_init__(self) -> None:
        if len({field.name for field in self.fields}) != len(self.fields):
            raise ValueError("Each tag field may be changed only once")
        AudioTags(pictures=self.pictures or ())

    def apply(self, original: AudioTags) -> AudioTags:
        names = {field.name for field in self.fields}
        values: TagValues = tuple(
            (key, value) for key, value in original.values if key.upper() not in names
        ) + tuple(
            (field.name, value) for field in self.fields for value in field.values
        )
        return AudioTags(
            values=values,
            pictures=original.pictures if self.pictures is None else self.pictures,
        )

    @property
    def empty(self) -> bool:
        return not self.fields and self.pictures is None
