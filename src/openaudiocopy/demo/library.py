"""An isolated saved collection for browsing and offline batch metadata review."""

from dataclasses import replace
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.external.musicbrainz.provider import MusicBrainzProvider
from openaudiocopy.external.resources import FetchMode, ResourceClient
from openaudiocopy.library.model import AlbumMetadata, DiscRecord, TrackRecord
from openaudiocopy.library.repository import Library

from .catalog import ALBUMS


def seed_library(path: Path, resources: ResourceClient) -> None:
    marker = path.with_suffix(".demo-seeded")
    if marker.exists():
        return
    library = Library(path)
    provider = MusicBrainzProvider(resources)
    cancel = CancellationToken()
    for index, album in enumerate(ALBUMS):
        result = provider.lookup(album.layout, cancel, mode=FetchMode.OFFLINE)
        record = result.candidates[0].record
        record = replace(
            record,
            identifier=str(uuid5(NAMESPACE_URL, "oac-library-demo:" + album.key)),
            artwork=(),
        )
        if index % 2:
            record = replace(
                record,
                metadata=replace(record.metadata, artist=None, genre=None),
                tracks=tuple(replace(track, title=None) for track in record.tracks),
            )
        _add_if_missing(library, record)
    old = DiscRecord(
        metadata=AlbumMetadata(
            title="Imported disc without positions", artist="Example archive"
        ),
        tracks=(TrackRecord(number=1, title="Unidentified track"),),
        identifier=str(uuid5(NAMESPACE_URL, "oac-library-demo:unknown")),
    )
    _add_if_missing(library, old)
    marker.write_text("1\n", encoding="ascii")


def _add_if_missing(library: Library, record: DiscRecord) -> None:
    # Stable demo IDs let an interrupted seed resume without duplicating records
    # or overwriting changes already made to the demo collection.
    with library._connection() as db:
        db.execute("BEGIN IMMEDIATE")
        try:
            exists = db.execute(
                "SELECT 1 FROM discs WHERE id=?", (record.identifier,)
            ).fetchone()
            if exists is None:
                Library._write(db, record, revision=1)
            db.execute("COMMIT")
        except BaseException:
            db.execute("ROLLBACK")
            raise
