"""M4A text atoms and freeform tags, preserving repeated native values."""

import io
from copy import deepcopy
from pathlib import Path

from mutagen.mp4 import MP4, AtomDataType, MP4Cover, MP4FreeForm, MP4Tags
from PIL import Image

from openaudiocopy.audiofiles.mp4_structure import inspect_alac
from openaudiocopy.core.models.encoding import AudioPicture, AudioTags
from openaudiocopy.core.tagging.model import TagEdit

from .model import ContainerTags
from .pictures import decode_picture, encode_picture

_TEXT = {
    "TITLE": "\xa9nam",
    "ALBUM": "\xa9alb",
    "ARTIST": "\xa9ART",
    "ALBUMARTIST": "aART",
    "COMPOSER": "\xa9wrt",
    "GENRE": "\xa9gen",
    "DATE": "\xa9day",
    "COMMENT": "\xa9cmt",
    "LYRICS": "\xa9lyr",
    "COPYRIGHT": "cprt",
    "ENCODER": "\xa9too",
}
_FREEFORM = "----:com.apple.iTunes:"
_PICTURES = _FREEFORM + "METADATA_BLOCK_PICTURE"
_NUMBERING = {
    "trkn": ("TRACKNUMBER", "TRACKTOTAL"),
    "disk": ("DISCNUMBER", "DISCTOTAL"),
}


def inspect(path: Path) -> ContainerTags:
    info = inspect_alac(path)
    document = MP4(path)
    stored = document.tags or MP4Tags()
    values = []
    warnings = []
    reverse = {atom: name for name, atom in _TEXT.items()}
    freeform: dict[str, tuple[str, ...]] = {}
    for atom, items in stored.items():
        if atom.startswith(_FREEFORM) and atom != _PICTURES:
            try:
                if any(value.dataformat != AtomDataType.UTF8 for value in items):
                    raise UnicodeError("Non-text freeform field")
                name = atom[len(_FREEFORM) :].upper()
                freeform[name] = freeform.get(name, ()) + tuple(
                    bytes(value).decode("utf-8") for value in items
                )
            except UnicodeError:
                warnings.append(
                    "Binary M4A fields are not included in converted metadata."
                )

    for atom, items in stored.items():
        if atom in reverse and reverse[atom] not in freeform:
            values.extend((reverse[atom], str(value)) for value in items)
        elif atom in _NUMBERING:
            number, total = _NUMBERING[atom]
            for pair in items:
                if number not in freeform and pair[0]:
                    values.append((number, str(pair[0])))
                if total not in freeform and pair[1]:
                    values.append((total, str(pair[1])))
        elif atom == "cpil" and "COMPILATION" not in freeform:
            values.append(("COMPILATION", "1" if items else "0"))
        elif (
            atom not in ("covr", _PICTURES)
            and not atom.startswith(_FREEFORM)
            and atom not in reverse
        ):
            warnings.append(
                "Additional M4A fields are not included in converted metadata."
            )
    values.extend((name, value) for name, items in freeform.items() for value in items)

    # covr has no picture roles or descriptions. A freeform FLAC picture block
    # retains those fields; ordinary players still see the front cover in covr.
    if _PICTURES in stored:
        pictures = tuple(
            decode_picture(bytes(value).decode("utf-8")) for value in stored[_PICTURES]
        )
    else:
        pictures = tuple(
            AudioPicture(bytes(value)) for value in (stored.get("covr") or ())
        )
    size = _metadata_size(stored)
    return ContainerTags(
        tags=AudioTags(tuple(values), pictures),
        duration=info.frames / 44100,
        byte_count=size,
        warnings=tuple(dict.fromkeys(warnings)),
    )


def _value_size(value: object) -> int:
    if isinstance(value, bytes):
        return len(value) + 16
    if isinstance(value, (list, tuple)):
        return sum(_value_size(item) for item in value)
    return len(str(value).encode("utf-8")) + 16


def validate(tags: AudioTags) -> None:
    if any(name.upper() == "METADATA_BLOCK_PICTURE" for name, _ in tags.values):
        raise ValueError("Use the artwork controls for embedded pictures")
    for picture in tags.pictures:
        encode_picture(picture)


def update(path: Path, edit: TagEdit, *, replace_all: bool = False) -> None:
    document = MP4(path)
    if document.tags is None:
        document.add_tags()
    stored = document.tags
    assert stored is not None
    if replace_all:
        stored.clear()
    _apply(stored, edit)
    document.save()


def prepared_size(path: Path, edit: TagEdit) -> int:
    stored = deepcopy(MP4(path).tags)
    if stored is None:
        stored = MP4Tags()
    _apply(stored, edit)
    return _metadata_size(stored)


def _metadata_size(stored: MP4Tags) -> int:
    return sum(
        len(str(key).encode()) + _value_size(value) for key, value in stored.items()
    )


def _apply(stored: MP4Tags, edit: TagEdit) -> None:
    fields = {field.name: field.values for field in edit.fields}
    numbering = {name for names in _NUMBERING.values() for name in names}
    for name, items in fields.items():
        if name in numbering:
            continue
        atom = _TEXT.get(name, _FREEFORM + name)
        stored.pop(atom, None)
        _remove_freeform(stored, name)
        if name == "COMPILATION":
            stored.pop("cpil", None)
        if not items:
            continue
        if name == "COMPILATION" and items in (("1",), ("0",)):
            stored["cpil"] = items == ("1",)
        elif name in _TEXT:
            stored[atom] = list(items)
        else:
            stored[_FREEFORM + name] = [MP4FreeForm(value.encode()) for value in items]
    _numbers(stored, fields)

    if edit.pictures is not None:
        stored.pop("covr", None)
        stored.pop(_PICTURES, None)
        if edit.pictures:
            if any(
                p.role != 3
                or p.description
                or not p.data.startswith((b"\xff\xd8\xff", b"\x89PNG\r\n\x1a\n"))
                for p in edit.pictures
            ):
                stored[_PICTURES] = [
                    MP4FreeForm(encode_picture(picture).encode())
                    for picture in edit.pictures
                ]
            covers = [
                _cover(picture.data) for picture in edit.pictures if picture.role == 3
            ]
            if covers:
                stored["covr"] = covers


def _numbers(stored: MP4Tags, fields: dict[str, tuple[str, ...]]) -> None:
    for atom, names in _NUMBERING.items():
        if not set(names) & fields.keys():
            continue
        current = (stored.get(atom) or [(0, 0)])[0]
        pair = list(current)
        for index, name in enumerate(names):
            if name not in fields:
                continue
            values = fields[name]
            _remove_freeform(stored, name)
            pair[index] = 0
            if (
                len(values) == 1
                and values[0].isascii()
                and values[0].isdigit()
                and 0 < int(values[0]) < 65536
            ):
                pair[index] = int(values[0])
                if str(pair[index]) == values[0]:
                    continue
            if values:
                # Numeric atoms cannot retain zero padding or repeated text.
                # Keep that spelling alongside the player-readable number.
                stored[_FREEFORM + name] = [
                    MP4FreeForm(value.encode()) for value in values
                ]
        stored.pop(atom, None)
        if any(pair):
            stored[atom] = [tuple(pair)]


def _cover(data: bytes) -> MP4Cover:
    if data.startswith(b"\xff\xd8\xff"):
        return MP4Cover(data, imageformat=MP4Cover.FORMAT_JPEG)
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return MP4Cover(data, imageformat=MP4Cover.FORMAT_PNG)
    # Preserve the original image in its picture block and provide a PNG
    # preview for players that only understand Apple's covr atom.
    with Image.open(io.BytesIO(data)) as image:
        output = io.BytesIO()
        image.convert("RGBA").save(output, format="PNG")
    return MP4Cover(output.getvalue(), imageformat=MP4Cover.FORMAT_PNG)


def _remove_freeform(stored: MP4Tags, name: str) -> None:
    for atom in tuple(stored):
        if atom.startswith(_FREEFORM) and atom[len(_FREEFORM) :].upper() == name:
            del stored[atom]


def restore_metadata(original: Path, destination: Path, edit: TagEdit) -> None:
    """Keep unrelated native atoms when corrected audio replaces an ALAC stream."""
    previous = MP4(original)
    document = MP4(destination)
    document.tags = deepcopy(previous.tags) if previous.tags is not None else MP4Tags()
    document.save()
    update(destination, edit)
