"""Explicit native replacement, removal and identifier preservation."""

import sqlite3
from contextlib import closing
from dataclasses import replace
from pathlib import Path

from support.musicbrainz import RECORDING, png, response
from support.outputs import image_drive

from openaudiocopy.application.metadata import MetadataService
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.external.musicbrainz.parser import parse_candidates
from openaudiocopy.external.resources import FetchMode
from openaudiocopy.importing.transport import decode_record, encode_record
from openaudiocopy.library.model import AlbumMetadata, DiscIdentifier
from openaudiocopy.library.repository import Library
from openaudiocopy.library.schema import VERSION
from openaudiocopy.metadata.artwork import inspect_artwork
from openaudiocopy.metadata.selection import changes, select_changes


def test_release_replacement_keeps_saved_tag_and_artwork_identity_consistent(
    tmp_path: Path,
) -> None:
    layout = image_drive().layout
    current = parse_candidates(response(layout), layout)[0].record
    unrelated = DiscIdentifier("catalog", "keep-me")
    current = replace(current, identifiers=(*current.identifiers, unrelated))
    release = "99999999-9999-4999-8999-999999999999"
    candidate = replace(
        current,
        identifiers=(DiscIdentifier("musicbrainz-release", release),),
        tags=(("MUSICBRAINZ_ALBUMID", release),),
    )
    accepted = select_changes(current, candidate, changes(current, candidate))
    assert unrelated in accepted.identifiers
    assert tuple(
        i.value for i in accepted.identifiers if i.scheme == "musicbrainz-release"
    ) == (release,)
    service = MetadataService(
        tmp_path / "library.sqlite3",
        None,
    )
    service.save(accepted, CancellationToken())
    reopened = service.lookup(
        layout, accepted, CancellationToken(), mode=FetchMode.OFFLINE
    ).candidates[0]
    assert reopened.release_id == release
    assert ("MUSICBRAINZ_ALBUMID", release) in reopened.record.tags


def test_review_includes_native_fields_and_boolean_values() -> None:
    layout = image_drive().layout
    current = parse_candidates(response(layout), layout)[0].record
    candidate = replace(
        current,
        metadata=replace(
            current.metadata,
            conductor="Conductor",
            ensemble="Ensemble",
            publisher="Label",
            performer="Performer",
            category="classical",
            extended="Album notes",
            track_number_start=7,
            various_artists=True,
        ),
        tracks=tuple(replace(t, extended="Track notes") for t in current.tracks),
    )
    accepted = select_changes(current, candidate, changes(current, candidate))
    assert accepted.metadata == candidate.metadata
    assert accepted.tracks == candidate.tracks
    assert accepted.metadata.various_artists is True
    reverted = select_changes(accepted, current, changes(accepted, current))
    assert reverted.metadata.various_artists is False


def test_native_save_replaces_artwork_and_respects_explicit_removals(
    tmp_path: Path,
) -> None:
    layout = image_drive().layout
    service = MetadataService(
        tmp_path / "library.sqlite3",
        None,
    )
    record = parse_candidates(response(layout), layout)[0].record
    first = service.save(
        replace(record, artwork=(inspect_artwork(png()),)), CancellationToken()
    )
    second = service.save(
        replace(first, artwork=(inspect_artwork(png("blue")),)), CancellationToken()
    )
    library = Library(service.library_path)
    assert library.count() == 1
    assert library.get(first.identifier).artwork == second.artwork
    cleared = replace(
        second,
        tags=(),
        artwork=(),
        tracks=tuple(replace(t, tags=()) for t in second.tracks),
    )
    service.save(cleared, CancellationToken())
    saved = library.get(first.identifier)
    assert (
        not saved.tags and not saved.artwork and all(not t.tags for t in saved.tracks)
    )
    assert saved.content_hash == cleared.content_hash


def test_acceptance_keeps_recording_ids_and_repeated_values_through_storage(
    tmp_path: Path,
) -> None:
    layout = image_drive().layout
    candidate = parse_candidates(response(layout), layout)[0].record
    current = replace(
        candidate,
        metadata=AlbumMetadata(title="My edit"),
        tags=(),
        identifiers=(),
        tracks=tuple(replace(t, title="", tags=()) for t in candidate.tracks),
    )
    selected = tuple(
        c
        for c in changes(current, candidate)
        if not (c.track == 0 and c.field == "title")
    )
    accepted = select_changes(current, candidate, selected)
    assert accepted.metadata.title == "My edit"
    assert accepted.tags[:2] == (("GENRE", "Jazz"), ("GENRE", "Fusion"))
    assert all(("MUSICBRAINZ_TRACKID", RECORDING) in t.tags for t in accepted.tracks)
    library = Library(tmp_path / "library.sqlite3")
    saved = library.save_metadata(accepted, CancellationToken())
    assert library.get(saved.identifier).content_hash == accepted.content_hash
    assert decode_record(encode_record(accepted)).content_hash == accepted.content_hash


def test_local_lookup_returns_saved_metadata(tmp_path: Path) -> None:
    layout = image_drive().layout
    service = MetadataService(tmp_path / "library.sqlite3", None)
    record = parse_candidates(response(layout), layout)[0].record
    service.save(record, CancellationToken())
    result = service.lookup(layout, record, CancellationToken(), mode=FetchMode.ONLINE)
    assert result.candidates[0].source == "Local library"


def test_initial_schema_stores_ordered_native_values_without_migrations(
    tmp_path: Path,
) -> None:
    path = tmp_path / "library.sqlite3"
    library = Library(path)
    layout = image_drive().layout
    record = parse_candidates(response(layout), layout)[0].record
    record = replace(record, tags=(("GENRE", "Jazz"), ("GENRE", "Fusion")))
    library.save_metadata(record, CancellationToken())

    saved = Library(path).get(record.identifier)
    assert saved == record
    with closing(sqlite3.connect(path)) as db, db:
        assert db.execute("SELECT version FROM schema_migrations").fetchall() == [
            (VERSION,),
        ]
        assert VERSION == 1
        assert (
            db.execute("SELECT content_hash FROM discs").fetchone()[0]
            == saved.content_hash
        )
