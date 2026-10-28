"""Resolve file and CUE metadata once for both CUE export and encoded audio."""

from collections import Counter
from collections.abc import Mapping
from dataclasses import replace

from openaudiocopy.core.cue.model import CueDocument, Track
from openaudiocopy.core.models.naming import NamingMetadata
from openaudiocopy.core.models.output import AlbumMetadata
from openaudiocopy.core.models.tags import TagValues, overlay_tags, tag_text

from .fields import normalize_fields
from .model import MetadataPreference

# These describe an album/disc and can be inherited by each track of an image.
# Unknown fields keep file scope; one-track sources retain their complete tag set.
ALBUM_TAGS = frozenset(
    {
        "ALBUM",
        "ALBUMARTIST",
        "DATE",
        "GENRE",
        "COMMENT",
        "COMPOSER",
        "DISCNUMBER",
        "DISCTOTAL",
        "COMPILATION",
        "BARCODE",
        "CDDB_DISCID",
        "MUSICBRAINZ_ALBUMID",
        "MUSICBRAINZ_ALBUMARTISTID",
        "MUSICBRAINZ_RELEASEGROUPID",
        "RELEASECOUNTRY",
        "RELEASESTATUS",
        "RELEASETYPE",
        "MEDIA",
    }
)


def inherited_file_tags(tags: TagValues, *, tracks: int) -> TagValues:
    if tracks == 1:
        return tags
    return tuple(pair for pair in tags if pair[0] in ALBUM_TAGS)


def _matching_fields(first: TagValues, second: TagValues) -> set[str]:
    """Compare repeated values without flattening their order or multiplicity."""
    return {
        key
        for key, _ in first
        if tuple(pair for pair in first if pair[0] == key)
        == tuple(pair for pair in second if pair[0] == key)
    }


def _track_defaults(tags: TagValues, number: int) -> TagValues:
    """Fill absent fields with native values, never their joined display text."""
    present = {key for key, _ in tags}
    if "TITLE" not in present:
        tags += (("TITLE", f"Track {number:02d}"),)
    if "ARTIST" not in present:
        tags += tuple(("ARTIST", value) for key, value in tags if key == "ALBUMARTIST")
    return tags


def resolve_metadata(
    document: CueDocument,
    source_tags: Mapping[str, TagValues],
    *,
    preference: MetadataPreference = MetadataPreference.EMBEDDED,
) -> CueDocument:
    if not isinstance(preference, MetadataPreference):
        raise ValueError("Unknown metadata preference")

    source_tags = {name: normalize_fields(tags) for name, tags in source_tags.items()}
    document = replace(
        document,
        tags=normalize_fields(document.tags),
        tracks=tuple(
            replace(track, tags=normalize_fields(track.tags))
            for track in document.tracks
        ),
    )
    sources = tuple(
        next(index.filename for index in track.indices if index.number == 1)
        for track in document.tracks
    )
    counts = Counter(sources)
    tracks: list[Track] = []
    for track, source in zip(document.tracks, sources, strict=True):
        inherited = inherited_file_tags(
            source_tags.get(source, ()), tracks=counts[source]
        )
        cue = overlay_tags(document.tags, track.tags)
        if preference == MetadataPreference.CUE:
            tags = overlay_tags(inherited, cue)
        else:
            tags = overlay_tags(cue, inherited)
        tags = _track_defaults(tags, track.number)
        tracks.append(
            replace(
                track,
                title=tag_text(tags, "TITLE"),
                performer=tag_text(tags, "ARTIST"),
                composer=tag_text(tags, "COMPOSER"),
                tags=tags,
            )
        )

    # Only shared album fields may become global CUE defaults. In particular,
    # one source's track identities or comments cannot spread to other tracks.
    common = set(ALBUM_TAGS)
    first_tags = tracks[0].tags
    for track in tracks[1:]:
        common.intersection_update(_matching_fields(first_tags, track.tags))
    album_tags = tuple(pair for pair in first_tags if pair[0] in common)

    # Preserve a declared album default when it still describes some tracks
    # and all others have an explicit resolved value. Never reintroduce a CUE
    # default over embedded values or spread it to a track missing that field.
    defaults = {
        key
        for key, _ in document.tags
        if key in ALBUM_TAGS
        and key not in common
        and all(any(name == key for name, _ in track.tags) for track in tracks)
        and any(key in _matching_fields(document.tags, track.tags) for track in tracks)
    }
    album_tags += tuple(pair for pair in document.tags if pair[0] in defaults)

    for index, track in enumerate(tracks):
        redundant = _matching_fields(track.tags, album_tags)
        tracks[index] = replace(
            track, tags=tuple(pair for pair in track.tags if pair[0] not in redundant)
        )

    album = AlbumMetadata(
        title=tag_text(first_tags, "ALBUM"),
        performer=tag_text(first_tags, "ALBUMARTIST"),
    )
    return replace(document, album=album, tags=album_tags, tracks=tuple(tracks))


def naming_metadata(tags: TagValues, first_track: int) -> NamingMetadata:
    number = tag_text(tags, "DISCNUMBER")
    total = tag_text(tags, "DISCTOTAL")

    def positive(value: str) -> int | None:
        if not value:
            return None
        if not value.isdecimal() or not 1 <= int(value) <= 65535:
            raise ValueError("Source disc numbers must be positive integers")
        return int(value)

    return NamingMetadata(
        year=tag_text(tags, "DATE"),
        genre=tag_text(tags, "GENRE"),
        composer=tag_text(tags, "COMPOSER"),
        comment=tag_text(tags, "COMMENT"),
        disc_id=tag_text(tags, "CDDB_DISCID"),
        disc_number=positive(number),
        disc_count=positive(total),
        first_track=first_track,
    )
