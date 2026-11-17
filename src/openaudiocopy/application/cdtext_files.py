"""Bounded CD-Text files and native metadata projection, without drive access."""

import os
import tempfile
from dataclasses import dataclass
from pathlib import Path

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.disc_metadata.cdt import encode_cdt, parse_cdt
from openaudiocopy.core.disc_metadata.cdtext import (
    DiscTextBlock,
    DiscTextResult,
    TextField,
)
from openaudiocopy.core.disc_metadata.cdtext_packs import MAX_PACKS, PACK_BYTES
from openaudiocopy.core.models.disc import DiscLayout
from openaudiocopy.core.models.tags import TagValues
from openaudiocopy.external.resources import FetchMode
from openaudiocopy.library.model import DiscRecord
from openaudiocopy.metadata.errors import MetadataLookupError
from openaudiocopy.metadata.models import LookupResult

from .disc_metadata import DiscMetadata, MetadataRead, MetadataStatus
from .disc_metadata_provider import disc_metadata_candidates

_TEXT_FIELDS = frozenset(
    ("TITLE", "ARTIST", "COMPOSER", "LYRICIST", "ARRANGER", "COMMENT")
)
_ALBUM_FIELDS = _TEXT_FIELDS | {"GENRE", "DISC_ID", "BARCODE"}
_TRACK_FIELDS = _TEXT_FIELDS | {"ISRC"}


@dataclass(frozen=True, slots=True)
class CdtFieldChoice:
    track: int
    name: str
    values: tuple[str, ...]


def _tag_values(number: int, tags: TagValues) -> dict[str, list[str]]:
    aliases = {"ALBUM": "TITLE", "ALBUMARTIST": "ARTIST"} if number == 0 else {}
    values: dict[str, list[str]] = {}
    for name, value in tags:
        key = aliases.get(name.upper(), name.upper())
        values.setdefault(key, []).append(value)
    return values


def cdt_field_choices(record: DiscRecord) -> tuple[CdtFieldChoice, ...]:
    choices = []
    scopes = ((0, record.tags), *((t.number, t.tags) for t in record.tracks))
    for number, tags in scopes:
        allowed = _ALBUM_FIELDS if number == 0 else _TRACK_FIELDS
        for name, values in _tag_values(number, tags).items():
            if name in allowed and len(values) > 1:
                choices.append(
                    CdtFieldChoice(number, name, tuple(dict.fromkeys(values)))
                )
    return tuple(choices)


def read_cdt(
    path: Path, track_numbers: tuple[int, ...], cancel: CancellationToken
) -> DiscTextResult:
    cancel.check()
    with path.open("rb") as stream:
        data = stream.read(MAX_PACKS * PACK_BYTES + 6)
    cancel.check()
    result = parse_cdt(data, track_numbers)
    cancel.check()
    return result


class CdtMetadataProvider:
    def __init__(self, path: Path) -> None:
        self.path = path

    def lookup(
        self, layout: DiscLayout, cancel: CancellationToken, *, mode: FetchMode
    ) -> LookupResult:
        try:
            parsed = read_cdt(self.path, tuple(t.number for t in layout.tracks), cancel)
        except ValueError as error:
            raise MetadataLookupError(f"CD-Text file: {error}") from error
        acquired = DiscMetadata(
            media_id=layout.media_id,
            text=MetadataRead(MetadataStatus.READ, parsed.blocks, parsed.issues),
            catalog=MetadataRead(MetadataStatus.SKIPPED),
            isrcs=(),
        )
        return disc_metadata_candidates(layout, acquired)


def _fields(
    number: int,
    tags: TagValues,
    projections: dict[str, str | None],
    allowed: frozenset[str],
    selected: dict[tuple[int, str], str],
) -> tuple[tuple[TextField, ...], tuple[str, ...]]:
    # Native lists cannot be flattened into CD-Text's single value per field.
    # A display projection may already contain a joined list, so inspect tags
    # before taking the projection for an edited ordinary field.
    values = _tag_values(number, tags)
    omitted = set(values) - allowed

    fields = []
    for name in sorted(allowed):
        entries = values.get(name, [])
        if len(entries) > 1 and (number, name) not in selected:
            scope = "Album" if number == 0 else f"Track {number:02d}"
            raise ValueError(
                f"{scope} {name} has repeated values; CD-Text supports one. "
                "Choose the value to export."
            )
        value = selected.get((number, name), projections.get(name))
        if value is None:
            value = entries[0] if entries else ""
        if value:
            fields.append(TextField(number, name, value))

    return tuple(fields), tuple(sorted(omitted))


@dataclass(frozen=True, slots=True)
class CdtExport:
    block: DiscTextBlock
    data: bytes
    notices: tuple[str, ...]


def prepare_cdt(
    record: DiscRecord,
    language: int,
    encoding: int,
    cancel: CancellationToken,
    *,
    selections: tuple[TextField, ...] = (),
) -> CdtExport:
    cancel.check()
    choices = {(c.track, c.name): c.values for c in cdt_field_choices(record)}
    selected: dict[tuple[int, str], str] = {}
    for field in selections:
        key = field.track, field.name
        if key in selected or field.value not in choices.get(key, ()):
            raise ValueError("Choose an original value for each repeated CD-Text field")
        selected[key] = field.value

    album = record.metadata
    fields, omitted = _fields(
        0,
        record.tags,
        {
            "TITLE": album.title,
            "ARTIST": album.artist,
            "COMPOSER": album.composer,
            "COMMENT": album.comment,
            "GENRE": album.genre,
            "BARCODE": album.upc,
        },
        _ALBUM_FIELDS,
        selected,
    )
    missing = set(omitted)
    for track in record.tracks:
        cancel.check()
        track_fields, omitted = _fields(
            track.number,
            track.tags,
            {
                "TITLE": track.title,
                "ARTIST": track.artist,
                "COMPOSER": track.composer,
            },
            _TRACK_FIELDS,
            selected,
        )
        fields += track_fields
        missing.update(omitted)
        if track.extended:
            missing.add("track extended information")

    for name in (
        "year",
        "performer",
        "conductor",
        "ensemble",
        "publisher",
        "extended",
        "disc_number",
        "disc_count",
    ):
        if getattr(album, name) not in (None, ""):
            missing.add(name.replace("_", " "))
    if record.artwork:
        missing.add("artwork")
    if record.identifiers:
        missing.add("external identifiers")
    notices = ()
    if missing:
        notices = ("Not included in CD-Text: " + ", ".join(sorted(missing)) + ".",)

    block = DiscTextBlock(number=0, language=language, fields=fields, encoding=encoding)
    data = encode_cdt((block,), tuple(t.number for t in record.tracks))
    cancel.check()
    return CdtExport(block=block, data=data, notices=notices)


def write_cdt(
    prepared: CdtExport, destination: Path, cancel: CancellationToken
) -> None:
    """Publish one reviewed file; cancellation leaves any old destination intact."""
    cancel.check()
    descriptor, name = tempfile.mkstemp(dir=destination.parent, prefix=".oac-cdt-")
    temporary = Path(name)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(prepared.data)
            stream.flush()
            os.fsync(stream.fileno())
        cancel.check()
        os.replace(temporary, destination)
    finally:
        temporary.unlink(missing_ok=True)
