"""Native library identity, conflicts and transaction boundaries."""

import sqlite3
from dataclasses import replace
from pathlib import Path

import pytest

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.models.units import SectorAddress, SectorCount
from openaudiocopy.library.merge import MergeMode
from openaudiocopy.library.model import (
    AlbumMetadata,
    Artwork,
    DiscIdentifier,
    DiscRecord,
    TrackRecord,
)
from openaudiocopy.library.repository import Library, StalePreviewError


def disc(title: str = "Album", *, start: int = 0) -> DiscRecord:
    return DiscRecord(
        AlbumMetadata(title=title, artist="Artist", comment="", conductor="Conductor"),
        (
            TrackRecord(
                1, "Track", start=SectorAddress(start), duration=SectorCount(15000)
            ),
        ),
        SectorAddress(start + 15000),
        (DiscIdentifier("cddb", "12345678"),),
        (Artwork(b"synthetic image bytes", "application/octet-stream"),),
    )


def test_round_trip_and_repeat_import(tmp_path: Path) -> None:
    library = Library(tmp_path / "library.sqlite")
    source = disc()

    assert library.commit(library.preview([source, source])).added == 1

    identifier = library.list_discs()[0][0]
    stored = library.get(identifier)

    assert stored == replace(source, identifier=identifier)
    assert stored.metadata.comment == ""
    assert stored.metadata.extended is None
    assert library.commit(library.preview([source])).unchanged == 1
    assert library.count() == 1


def test_conflicts_and_merge_choices(tmp_path: Path) -> None:
    library = Library(tmp_path / "library.sqlite")
    source = disc()
    library.commit(library.preview([source]))
    incoming = replace(
        source, metadata=replace(source.metadata, title="Different", genre="Jazz")
    )
    preview = library.preview([incoming])

    assert [conflict.field for conflict in preview[0].conflicts] == ["album.title"]
    assert library.commit(preview).updated == 1

    identifier = library.list_discs()[0][0]
    stored = library.get(identifier)

    assert stored.metadata.title == "Album"
    assert stored.metadata.genre == "Jazz"
    assert (
        library.commit(library.preview([incoming]), {0: MergeMode.USE_IMPORTED}).updated
        == 1
    )
    assert library.get(identifier).metadata.title == "Different"


def test_cddb_collision_requires_review(tmp_path: Path) -> None:
    library = Library(tmp_path / "library.sqlite")
    library.commit(library.preview([disc()]))
    preview = library.preview([disc("Other disc", start=75)])

    assert preview[0].target is None and preview[0].identity_conflict

    with pytest.raises(ValueError, match="ambiguous"):
        library.commit(preview)

    assert library.count() == 1
    assert library.commit(preview, {0: MergeMode.SEPARATE}).added == 1
    assert library.count() == 2


def test_conflicting_rows_in_same_batch_cannot_overwrite(tmp_path: Path) -> None:
    library = Library(tmp_path / "library.sqlite")

    for populated in (False, True):
        if populated:
            library.commit(library.preview([disc()]))

        preview = library.preview([disc("One"), disc("Two")])

        assert preview[1].target is None and preview[1].identity_conflict

        count = library.count()

        with pytest.raises(ValueError, match="ambiguous"):
            library.commit(preview)

        assert library.count() == count

        library.commit(preview, {1: MergeMode.SKIP})

        assert library.count() == 1


def test_incomplete_identity_never_invents_toc(tmp_path: Path) -> None:
    library = Library(tmp_path / "library.sqlite")
    source = replace(disc(), tracks=(TrackRecord(1, "Title"),), lead_out=None)

    assert source.toc_hash is None

    library.commit(library.preview([source]))

    assert library.commit(library.preview([source])).unchanged == 1

    preview = library.preview([replace(source, metadata=AlbumMetadata(title="Other"))])

    assert preview[0].identity_conflict

    library.commit(preview, {0: MergeMode.SKIP})

    assert library.count() == 1


def test_multiple_editions_with_same_toc_require_review(tmp_path: Path) -> None:
    library = Library(tmp_path / "library.sqlite")
    library.commit(library.preview([disc()]))
    library.commit(library.preview([disc("Second edition")]), {0: MergeMode.SEPARATE})
    preview = library.preview([disc("Third edition")])

    assert preview[0].identity_conflict and preview[0].target is None
    # An exact repeated edition remains idempotent despite shared geometry.
    assert library.commit(library.preview([disc("Second edition")])).unchanged == 1

    both = library.preview([disc(), disc("Second edition")])

    assert not any(item.identity_conflict for item in both)
    assert library.commit(both).unchanged == 2


def test_stale_preview_rejects_change(tmp_path: Path) -> None:
    library = Library(tmp_path / "library.sqlite")
    preview = library.preview([disc()])
    library.commit(preview)

    with pytest.raises(StalePreviewError):
        library.commit(preview)

    stale = library.preview([disc("Stale")])
    library.commit(library.preview([disc("New")]), {0: MergeMode.USE_IMPORTED})

    with pytest.raises(StalePreviewError):
        library.commit(stale)

    assert library.count() == 1


def test_cancel_rolls_back_rows_already_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    library = Library(tmp_path / "library.sqlite")
    records = [disc(), replace(disc("Unrelated", start=200), identifiers=())]
    preview = library.preview(records)
    token = CancellationToken()
    original = library._write
    writes = []

    def write(db: sqlite3.Connection, record: DiscRecord, revision: int) -> None:
        original(db, record, revision)
        writes.append(record.identifier)
        token.cancel()

    monkeypatch.setattr(library, "_write", write)

    with pytest.raises(JobCancelled):
        library.commit(preview, cancel=token)

    assert len(writes) == 1 and library.count() == 0

    with sqlite3.connect(library.path) as db:
        assert db.execute("SELECT COUNT(*) FROM artwork").fetchone()[0] == 0


def test_future_or_foreign_database_not_modified(tmp_path: Path) -> None:
    path = tmp_path / "foreign.sqlite"

    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE unrelated(value TEXT)")

    before = path.read_bytes()

    with pytest.raises(ValueError, match="not an OpenAudioCopy"):
        Library(path)

    assert path.read_bytes() == before

    path = tmp_path / "future.sqlite"
    Library(path)

    with sqlite3.connect(path) as db:
        db.execute("INSERT INTO schema_migrations(version) VALUES(999)")

    before = path.read_bytes()

    with pytest.raises(ValueError, match="schema version"):
        Library(path)

    assert path.read_bytes() == before


@pytest.mark.parametrize("old_version", [1, 2, 3])
def test_old_development_checksum_schema_is_rejected_without_modification(
    tmp_path: Path, old_version: int
) -> None:
    path = tmp_path / "old.sqlite"
    library = Library(path)
    library.commit(library.preview([disc()]))

    with sqlite3.connect(path) as db:
        db.execute("ALTER TABLE checksum_results DROP COLUMN complete")
        if old_version == 3:
            db.execute(
                "ALTER TABLE checksum_results ADD COLUMN complete "
                "INTEGER NOT NULL DEFAULT 1 CHECK(complete IN (0,1))"
            )
        db.execute("UPDATE schema_migrations SET version=?", (old_version,))

    before = path.read_bytes()
    with pytest.raises(ValueError, match="schema"):
        Library(path)

    assert path.read_bytes() == before


def test_native_track_numbering_is_separate_from_display_numbering() -> None:
    source = disc()
    tagged = replace(source, metadata=replace(source.metadata, track_number_start=12))

    assert tagged.toc_hash == source.toc_hash
    assert tagged.content_hash != source.content_hash

    with pytest.raises(ValueError, match="overlap"):
        replace(
            source, tracks=(*source.tracks, TrackRecord(2, start=SectorAddress(100)))
        )
