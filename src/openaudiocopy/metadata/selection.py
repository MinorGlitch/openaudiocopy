"""Review individual metadata changes without altering disc geometry or audio."""

from dataclasses import dataclass, replace

from openaudiocopy.core.models.tags import TagValues, overlay_tags, tag_text
from openaudiocopy.library.model import AlbumMetadata, DiscRecord, TrackRecord

ALBUM_FIELDS = (
    "title",
    "artist",
    "year",
    "genre",
    "composer",
    "performer",
    "conductor",
    "ensemble",
    "publisher",
    "comment",
    "category",
    "upc",
    "extended",
    "disc_number",
    "disc_count",
    "track_number_start",
    "various_artists",
)
TRACK_FIELDS = ("title", "artist", "composer", "extended")
ALBUM_TAG_FIELDS: dict[str, tuple[str, ...]] = {
    "title": ("ALBUM",),
    "artist": ("ALBUMARTIST",),
    "year": ("DATE",),
    "genre": ("GENRE",),
    "composer": ("COMPOSER",),
    "performer": ("PERFORMER",),
    "conductor": ("CONDUCTOR",),
    "ensemble": ("ENSEMBLE",),
    "publisher": ("LABEL", "PUBLISHER"),
    "comment": ("COMMENT",),
    "upc": ("BARCODE", "UPC"),
}
TRACK_TAG_FIELDS: dict[str, tuple[str, ...]] = {
    "title": ("TITLE",),
    "artist": ("ARTIST",),
    "composer": ("COMPOSER",),
}
SORT_TAGS = {
    "ALBUM": "ALBUMSORT",
    "TITLE": "TITLESORT",
    "ALBUMARTIST": "ALBUMARTISTSORT",
    "ARTIST": "ARTISTSORT",
    "COMPOSER": "COMPOSERSORT",
    "CONDUCTOR": "CONDUCTORSORT",
    "SOLOIST": "SOLOISTSORT",
}
REVIEW_TAGS = {
    "COMMENT": "Comment",
    "GENRE": "Genre",
    "ISRC": "ISRC",
    "LYRICIST": "Songwriter",
    "ARRANGER": "Arranger",
    "DISC_ID": "Disc identifier",
    "CONDUCTOR": "Conductor",
    "ENSEMBLE": "Ensemble",
    "CHOIR": "Choir",
    "SOLOIST": "Soloist",
    "STYLE": "Style",
    "CATALOGNUMBER": "Catalogue number",
    "RELEASECOUNTRY": "Release country",
    "LANGUAGE": "Language",
    "PERIOD": "Period",
    "INSTRUMENT": "Instrument",
}


def _tag_fields(number: int) -> dict[str, tuple[str, ...]]:
    return ALBUM_TAG_FIELDS if number == 0 else TRACK_TAG_FIELDS


def _select_tags(
    current: TagValues,
    proposed: TagValues,
    names: tuple[str, ...],
    value: str,
    original: str,
    previous: str,
) -> TagValues:
    """Copy raw values only for an accepted field; edits replace its projection."""
    incoming = tuple(pair for pair in proposed if pair[0] in names)
    existing = tuple(pair for pair in current if pair[0] in names)
    selected = existing
    if incoming and value == original:
        selected = incoming
    elif (incoming or existing) and value != "; ".join(text for _, text in existing):
        selected = ((names[0], value),) if value else ()

    sorts = {SORT_TAGS[name] for name in names if name in SORT_TAGS}
    incoming_sorts = tuple(pair for pair in proposed if pair[0] in sorts)
    selected_sorts = tuple(pair for pair in current if pair[0] in sorts)
    if value != original:
        selected_sorts = ()
    elif incoming_sorts:
        selected_sorts = incoming_sorts
    elif value != previous:
        selected_sorts = ()

    retained = tuple(pair for pair in current if pair[0] not in (*names, *sorts))
    return retained + selected + selected_sorts


def _unreviewed_tags(tags: TagValues, number: int) -> TagValues:
    reviewed = {name for names in _tag_fields(number).values() for name in names} | set(
        REVIEW_TAGS
    )
    reviewed.update(SORT_TAGS.values())
    return tuple(pair for pair in tags if pair[0] not in reviewed)


def _display(value: str | int | None) -> str:
    if isinstance(value, bool):
        return "Yes" if value else "No"
    return "" if value is None else str(value)


def _accepted_value(change: MetadataChange) -> str | int:
    if change.field in ("disc_number", "disc_count", "track_number_start"):
        return int(change.proposed)
    if change.field == "various_artists":
        if change.proposed.casefold() not in ("yes", "no"):
            raise ValueError("Various artists must be Yes or No")
        return change.proposed.casefold() == "yes"
    return change.proposed


@dataclass(frozen=True, slots=True)
class MetadataChange:
    track: int
    field: str
    current: str
    proposed: str

    @property
    def label(self) -> str:
        scope = "Album" if not self.track else f"Track {self.track:02d}"
        if self.field.startswith("tag:"):
            return f"{scope} · {REVIEW_TAGS[self.field[4:]]}"
        return f"{scope} · {self.field.replace('_', ' ')}"


def changes(current: DiscRecord, candidate: DiscRecord) -> tuple[MetadataChange, ...]:
    if [t.number for t in current.tracks] != [t.number for t in candidate.tracks]:
        raise ValueError("Candidate tracks do not match the loaded audio disc")
    result = []
    for number, old, new, fields in (
        (0, current.metadata, candidate.metadata, ALBUM_FIELDS),
        *(
            (a.number, a, b, TRACK_FIELDS)
            for a, b in zip(current.tracks, candidate.tracks, strict=True)
        ),
    ):
        for key in fields:
            value = getattr(new, key)
            if value not in (None, ""):
                result.append(
                    MetadataChange(
                        number, key, _display(getattr(old, key)), _display(value)
                    )
                )
    for number, old_tags, new_tags in (
        (0, current.tags, candidate.tags),
        *(
            (a.number, a.tags, b.tags)
            for a, b in zip(current.tracks, candidate.tracks, strict=True)
        ),
    ):
        for key in REVIEW_TAGS:
            # Album comments/genres already have native fields; their track
            # counterparts are tags. Offer each value only once in the review.
            if key in {
                name for names in _tag_fields(number).values() for name in names
            }:
                continue
            incoming = tuple(value for name, value in new_tags if name == key)
            if incoming:
                result.append(
                    MetadataChange(
                        number,
                        "tag:" + key,
                        "; ".join(value for name, value in old_tags if name == key),
                        "; ".join(incoming),
                    )
                )
    return tuple(result)


def select_changes(
    current: DiscRecord, candidate: DiscRecord, selected: tuple[MetadataChange, ...]
) -> DiscRecord:
    permitted = {(change.track, change.field) for change in changes(current, candidate)}
    if len({(c.track, c.field) for c in selected}) != len(selected) or any(
        (c.track, c.field) not in permitted for c in selected
    ):
        raise ValueError("Unknown or duplicate metadata selection")

    def apply[T: (AlbumMetadata, TrackRecord)](
        old: T, new: T, number: int, tags: tuple[tuple[str, str], ...]
    ) -> tuple[T, tuple[tuple[str, str], ...]]:
        updates: dict[str, str | int] = {}
        for change in selected:
            if change.track != number:
                continue
            if change.field.startswith("tag:"):
                key = change.field[4:]
                incoming_tags = (
                    candidate.tags if number == 0 else getattr(new, "tags", ())
                )
                incoming = tuple(pair for pair in incoming_tags if pair[0] == key)
                tags = _select_tags(
                    tags,
                    incoming_tags,
                    (key,),
                    change.proposed,
                    tag_text(incoming, key),
                    tag_text(tags, key),
                )
                continue
            updates[change.field] = _accepted_value(change)
            names = _tag_fields(number).get(change.field)
            if names is not None:
                incoming_tags = (
                    candidate.tags if number == 0 else getattr(new, "tags", ())
                )
                tags = _select_tags(
                    tags,
                    incoming_tags,
                    names,
                    change.proposed,
                    _display(getattr(new, change.field)),
                    _display(getattr(old, change.field)),
                )
        return replace(old, **updates), tags

    metadata, tags = apply(current.metadata, candidate.metadata, 0, current.tags)
    tracks = []
    for old, new in zip(current.tracks, candidate.tracks, strict=True):
        track, values = apply(old, new, old.number, old.tags)
        if any(change.track == old.number for change in selected):
            values = overlay_tags(
                values,
                _unreviewed_tags(new.tags, old.number),
            )
        tracks.append(replace(track, tags=values))
    if selected:
        tags = overlay_tags(
            tags,
            _unreviewed_tags(candidate.tags, 0),
        )
    identifiers = current.identifiers
    if selected:
        schemes = {identifier.scheme for identifier in candidate.identifiers}
        identifiers = tuple(
            sorted(
                {i for i in current.identifiers if i.scheme not in schemes}
                | set(candidate.identifiers)
            )
        )
    return replace(
        current,
        metadata=metadata,
        tracks=tuple(tracks),
        tags=tags,
        identifiers=identifiers,
    )
