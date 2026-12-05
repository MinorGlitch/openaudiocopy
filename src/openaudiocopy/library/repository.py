"""Transactional native library access and optimistic import previews."""

import sqlite3
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, fields, replace
from pathlib import Path
from uuid import uuid4

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.checksums import ChecksumResult, result_from_dict

from .merge import Conflict, MergeMode, conflicts, merge_records
from .model import AlbumMetadata, Artwork, DiscIdentifier, DiscRecord, TrackRecord
from .schema import APPLICATION_ID, SCHEMA, validate_library_schema

METADATA_COLUMNS = tuple(attribute.name for attribute in fields(AlbumMetadata))


class StalePreviewError(ValueError):
    """The library changed after the user reviewed the import."""


@dataclass(frozen=True, slots=True)
class PreviewItem:
    source: DiscRecord
    target: DiscRecord | None
    revision: int | None
    related_ids: tuple[str, ...]
    identity_conflict: bool
    conflicts: tuple[Conflict, ...]


@dataclass(frozen=True, slots=True)
class CommitResult:
    added: int = 0
    updated: int = 0
    unchanged: int = 0
    skipped: int = 0


@dataclass(frozen=True, slots=True)
class NameSuggestions:
    """Names offered while typing an artist or a composer."""

    artists: tuple[str, ...] = ()
    composers: tuple[str, ...] = ()


class Library:
    def __init__(self, path: Path) -> None:
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)

        with self._connection() as db:
            db.execute("BEGIN IMMEDIATE")

            try:
                app_id = db.execute("PRAGMA application_id").fetchone()[0]
                tables = db.execute(
                    "SELECT name FROM sqlite_master "
                    "WHERE type='table' AND name NOT GLOB 'sqlite_*'"
                ).fetchall()

                if app_id == 0 and not tables:
                    for statement in SCHEMA:
                        db.execute(statement)

                    db.execute(f"PRAGMA application_id = {APPLICATION_ID}")
                elif app_id != APPLICATION_ID:
                    raise ValueError("This is not an OpenAudioCopy library")

                validate_library_schema(db)
                db.execute("COMMIT")
            except BaseException:
                db.execute("ROLLBACK")
                raise

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        db = sqlite3.connect(self.path, isolation_level=None, timeout=3)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")

        try:
            yield db
        finally:
            db.close()

    def find_by_toc(self, toc_hash: str) -> tuple[DiscRecord, ...]:
        with self._connection() as db:
            return tuple(
                self._get(db, row["id"])
                for row in db.execute(
                    "SELECT id FROM discs WHERE toc_hash=? ORDER BY id LIMIT 200",
                    (toc_hash,),
                ).fetchall()
            )

    def count(self) -> int:
        with self._connection() as db:
            return db.execute("SELECT COUNT(*) FROM discs").fetchone()[0]

    def name_suggestions(self, limit: int = 5000) -> NameSuggestions:
        """Artist and composer names of the saved discs, most used first.

        Artists include album artists, performers and track artists; as in EAC,
        names of two characters or fewer are left out.
        """
        queries = (
            "SELECT artist AS name FROM discs UNION ALL "
            "SELECT performer FROM discs UNION ALL SELECT artist FROM tracks",
            "SELECT composer AS name FROM discs UNION ALL SELECT composer FROM tracks",
        )
        with self._connection() as db:
            artists, composers = (
                tuple(
                    row["name"]
                    for row in db.execute(
                        f"SELECT name, COUNT(*) AS uses FROM ({query}) "
                        "WHERE length(trim(name)) > 2 GROUP BY name "
                        "ORDER BY uses DESC, name LIMIT ?",
                        (limit,),
                    )
                )
                for query in queries
            )
        return NameSuggestions(artists, composers)

    def list_discs(
        self,
        *,
        limit: int = 200,
        offset: int = 0,
    ) -> tuple[tuple[str, str | None, str | None], ...]:
        if not 1 <= limit <= 1000 or offset < 0:
            raise ValueError("Invalid library page")

        with self._connection() as db:
            return tuple(
                (row["id"], row["artist"], row["title"])
                for row in db.execute(
                    "SELECT id,artist,title FROM discs "
                    "ORDER BY artist,title,id LIMIT ? OFFSET ?",
                    (limit, offset),
                )
            )

    def get(self, identifier: str) -> DiscRecord:
        with self._connection() as db:
            return self._get(db, identifier)

    def update(self, record: DiscRecord, expected_hash: str) -> None:
        """Save an explicit native edit only if the reviewed record is unchanged."""
        with self._connection() as db:
            db.execute("BEGIN IMMEDIATE")

            try:
                row = db.execute(
                    "SELECT revision,content_hash FROM discs WHERE id=?",
                    (record.identifier,),
                ).fetchone()
                if row is None or row["content_hash"] != expected_hash:
                    raise StalePreviewError(
                        "This disc changed; reopen it before saving"
                    )

                if record.content_hash != expected_hash:
                    self._write(db, record, row["revision"] + 1)

                db.execute("COMMIT")
            except BaseException:
                db.execute("ROLLBACK")
                raise

    def save_metadata(
        self, record: DiscRecord, cancel: CancellationToken
    ) -> DiscRecord:
        """Replace accepted native metadata, retaining existing checksum history.

        An explicit library identity wins. Otherwise a unique TOC match identifies
        the saved disc; ambiguous editions remain separate records.
        """
        with self._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                cancel.check()
                rows = db.execute(
                    "SELECT id,revision FROM discs WHERE id=?",
                    (record.identifier,),
                ).fetchall()
                if not rows and record.toc_hash:
                    rows = db.execute(
                        "SELECT id,revision FROM discs WHERE toc_hash=?",
                        (record.toc_hash,),
                    ).fetchall()
                revision = 1
                if len(rows) == 1:
                    existing = self._get(db, rows[0]["id"])
                    if existing.toc_hash != record.toc_hash:
                        raise ValueError("Saved disc identity has different geometry")
                    record = replace(
                        record,
                        identifier=existing.identifier,
                        checksums=tuple(
                            dict.fromkeys((*existing.checksums, *record.checksums))
                        ),
                    )
                    revision = rows[0]["revision"] + 1
                self._write(db, record, revision)
                cancel.check()
                db.execute("COMMIT")
                return record
            except BaseException:
                db.execute("ROLLBACK")
                raise

    def save_checksums(
        self, seed: DiscRecord, checksums: tuple[ChecksumResult, ...]
    ) -> DiscRecord:
        """Append run results without replacing a saved edition's metadata."""
        with self._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                rows = db.execute(
                    "SELECT id,revision FROM discs WHERE id=?", (seed.identifier,)
                ).fetchall()
                if not rows and seed.toc_hash:
                    rows = db.execute(
                        "SELECT id,revision FROM discs WHERE toc_hash=?",
                        (seed.toc_hash,),
                    ).fetchall()
                record, revision = seed, 1
                if len(rows) == 1:
                    record = self._get(db, rows[0]["id"])
                    if record.toc_hash != seed.toc_hash:
                        raise ValueError("Saved disc identity has different geometry")
                    revision = rows[0]["revision"] + 1
                record = replace(record, checksums=(*record.checksums, *checksums))
                self._write(db, record, revision)
                db.execute("COMMIT")
                return record
            except BaseException:
                db.execute("ROLLBACK")
                raise

    @staticmethod
    def _get(db: sqlite3.Connection, identifier: str) -> DiscRecord:
        row = db.execute("SELECT * FROM discs WHERE id=?", (identifier,)).fetchone()
        if row is None:
            raise KeyError("Disc no longer exists")

        values = {key: row[key] for key in METADATA_COLUMNS}
        values["various_artists"] = (
            bool(row["various_artists"]) if row["various_artists"] is not None else None
        )
        metadata = AlbumMetadata(**values)

        def tags(number: int) -> tuple[tuple[str, str], ...]:
            return tuple(
                (item["name"], item["value"])
                for item in db.execute(
                    "SELECT name,value FROM metadata_tags "
                    "WHERE disc_id=? AND track_number=? ORDER BY position",
                    (identifier, number),
                )
            )

        tracks = tuple(
            TrackRecord(
                tags=tags(track["number"]),
                **{
                    key: track[key]
                    for key in (
                        "number",
                        "title",
                        "artist",
                        "composer",
                        "extended",
                        "start",
                        "duration",
                    )
                },
            )
            for track in db.execute(
                "SELECT * FROM tracks WHERE disc_id=? ORDER BY number", (identifier,)
            )
        )

        identifiers = tuple(
            DiscIdentifier(value["scheme"], value["value"])
            for value in db.execute(
                "SELECT scheme,value FROM disc_identifiers "
                "WHERE disc_id=? ORDER BY scheme,value",
                (identifier,),
            )
        )

        artwork = tuple(
            Artwork(art["data"], art["media_type"], art["role"])
            for art in db.execute(
                "SELECT a.data,a.media_type,d.role FROM disc_artwork d "
                "JOIN artwork a ON a.digest=d.digest "
                "WHERE d.disc_id=? ORDER BY d.position",
                (identifier,),
            )
        )

        checksums = []

        for checksum in db.execute(
            "SELECT * FROM checksum_results WHERE disc_id=? "
            "ORDER BY track_number,purpose,fingerprint",
            (identifier,),
        ):
            checksums.append(
                result_from_dict(
                    {
                        "track_number": checksum["track_number"],
                        "definition": {
                            key: checksum[key]
                            for key in ("algorithm", "zero_samples", "pcm_format")
                        },
                        "purpose": checksum["purpose"],
                        "value": checksum["value"],
                        "origin": checksum["origin"],
                        "run_id": checksum["run_id"],
                        "presence": checksum["presence"],
                        "coverage": {
                            **{
                                key: checksum[key]
                                for key in (
                                    "disc_toc",
                                    "start_frame",
                                    "frame_count",
                                    "read_offset_frames",
                                    "processing",
                                )
                            },
                            "complete": (
                                bool(checksum["complete"])
                                if checksum["complete"] is not None
                                else None
                            ),
                        }
                        if checksum["disc_toc"] is not None
                        else None,
                    }
                )
            )

        return DiscRecord(
            metadata,
            tracks,
            row["lead_out"],
            identifiers,
            artwork,
            identifier,
            tuple(checksums),
            tags(0),
        )

    @staticmethod
    def _related(db: sqlite3.Connection, source: DiscRecord) -> tuple[str, ...]:
        found = {
            row[0]
            for row in db.execute(
                "SELECT id FROM discs WHERE content_hash=? OR toc_hash=?",
                (source.content_hash, source.toc_hash),
            )
        }

        for identifier in source.identifiers:
            found.update(
                row[0]
                for row in db.execute(
                    "SELECT disc_id FROM disc_identifiers WHERE scheme=? AND value=?",
                    (identifier.scheme, identifier.value),
                )
            )

        return tuple(sorted(found))

    def preview(
        self,
        records: Sequence[DiscRecord],
        cancel: CancellationToken | None = None,
    ) -> tuple[PreviewItem, ...]:
        token = cancel or CancellationToken()
        result = []
        seen: set[str] = set()
        batch_tocs: dict[str, DiscRecord] = {}
        batch_ids: dict[DiscIdentifier, DiscRecord] = {}
        batch_targets: dict[str, DiscRecord] = {}

        with self._connection() as db:
            db.execute("BEGIN")

            for source in records:
                token.check()

                if source.content_hash in seen:
                    continue

                seen.add(source.content_hash)
                related = self._related(db, source)
                exact = db.execute(
                    "SELECT id,revision FROM discs WHERE content_hash=? ORDER BY id",
                    (source.content_hash,),
                ).fetchall()
                toc = (
                    db.execute(
                        "SELECT id,revision FROM discs WHERE toc_hash=? ORDER BY id",
                        (source.toc_hash,),
                    ).fetchall()
                    if source.toc_hash
                    else []
                )
                if exact:
                    match = exact[0]
                elif len(toc) == 1:
                    match = toc[0]
                else:
                    match = None

                target = self._get(db, match["id"]) if match is not None else None
                # A later source row must not overwrite another row from this same
                # preview. Different incoming versions require separate/skip review.
                earlier = batch_tocs.get(source.toc_hash or "")

                if earlier is None:
                    earlier = next(
                        (
                            batch_ids[value]
                            for value in source.identifiers
                            if value in batch_ids
                        ),
                        None,
                    )

                if earlier is None and target is not None:
                    earlier = batch_targets.get(target.identifier)

                if exact:
                    # Previously imported separate editions can share IDs/geometry.
                    # An exact match keeps repeat imports idempotent
                    # for the whole batch.
                    earlier = None

                if earlier is not None:
                    target = None

                comparison = earlier or target
                result.append(
                    PreviewItem(
                        source,
                        target,
                        match["revision"] if match and target else None,
                        related,
                        (bool(related) and target is None) or earlier is not None,
                        conflicts(comparison, source) if comparison is not None else (),
                    )
                )

                if source.toc_hash:
                    batch_tocs[source.toc_hash] = source

                batch_ids.update(dict.fromkeys(source.identifiers, source))

                if target is not None:
                    batch_targets[target.identifier] = source

        return tuple(result)

    def commit(
        self,
        preview: Sequence[PreviewItem],
        decisions: Mapping[int, MergeMode] | None = None,
        cancel: CancellationToken | None = None,
    ) -> CommitResult:
        token = cancel or CancellationToken()
        choices = decisions or {}
        if any(
            type(index) is not int or not 0 <= index < len(preview) for index in choices
        ):
            raise ValueError("Unknown import decision index")

        if any(not isinstance(mode, MergeMode) for mode in choices.values()):
            raise ValueError("Unknown import decision")

        totals = {"added": 0, "updated": 0, "unchanged": 0, "skipped": 0}

        with self._connection() as db:
            db.execute("BEGIN IMMEDIATE")

            try:
                for index, item in enumerate(preview):
                    token.check()
                    mode = choices.get(index, MergeMode.FILL_MISSING)
                    if item.identity_conflict and mode not in (
                        MergeMode.SEPARATE,
                        MergeMode.SKIP,
                    ):
                        raise ValueError(
                            "Choose import separately or skip "
                            "for an ambiguous disc identity"
                        )

                    if mode == MergeMode.SKIP:
                        continue

                    if self._related(db, item.source) != item.related_ids:
                        raise StalePreviewError(
                            "Matching library records changed; review the import again"
                        )

                    if item.target is not None:
                        row = db.execute(
                            "SELECT revision,content_hash FROM discs WHERE id=?",
                            (item.target.identifier,),
                        ).fetchone()
                        # A deleted record can return through restore with a
                        # reused revision. Check the reviewed contents as well.
                        if (
                            row is None
                            or row["revision"] != item.revision
                            or row["content_hash"] != item.target.content_hash
                        ):
                            raise StalePreviewError(
                                "Library metadata changed; review the import again"
                            )

                for index, item in enumerate(preview):
                    token.check()
                    mode = choices.get(index, MergeMode.FILL_MISSING)

                    if mode == MergeMode.SKIP:
                        totals["skipped"] += 1
                    elif item.target is None or mode == MergeMode.SEPARATE:
                        self._write(
                            db, replace(item.source, identifier=str(uuid4())), 1
                        )
                        totals["added"] += 1
                    else:
                        merged = merge_records(item.target, item.source, mode)

                        if merged.content_hash == item.target.content_hash:
                            totals["unchanged"] += 1
                        else:
                            self._write(db, merged, (item.revision or 0) + 1)
                            totals["updated"] += 1

                token.check()
                db.execute("COMMIT")
            except BaseException:
                db.execute("ROLLBACK")
                raise

        return CommitResult(**totals)

    @staticmethod
    def _write(db: sqlite3.Connection, record: DiscRecord, revision: int) -> None:
        columns = (
            "id",
            "revision",
            "toc_hash",
            "content_hash",
            "lead_out",
            *METADATA_COLUMNS,
        )
        values = (
            record.identifier,
            revision,
            record.toc_hash,
            record.content_hash,
            record.lead_out,
            *(getattr(record.metadata, key) for key in METADATA_COLUMNS),
        )

        assignments = ",".join(f"{key}=excluded.{key}" for key in columns[1:])
        db.execute(
            f"INSERT INTO discs({','.join(columns)}) "
            f"VALUES({','.join('?' for _ in columns)}) "
            f"ON CONFLICT(id) DO UPDATE SET {assignments},updated_at=CURRENT_TIMESTAMP",
            values,
        )

        for table in ("tracks", "disc_identifiers", "disc_artwork"):
            db.execute(f"DELETE FROM {table} WHERE disc_id=?", (record.identifier,))

        for track in record.tracks:
            db.execute(
                "INSERT INTO tracks("
                "disc_id,number,title,artist,composer,extended,start,duration) "
                "VALUES(?,?,?,?,?,?,?,?)",
                (
                    record.identifier,
                    track.number,
                    track.title,
                    track.artist,
                    track.composer,
                    track.extended,
                    track.start,
                    track.duration,
                ),
            )

        for identifier in set(record.identifiers):
            db.execute(
                "INSERT INTO disc_identifiers VALUES(?,?,?)",
                (record.identifier, identifier.scheme, identifier.value),
            )

        for checksum in set(record.checksums):
            coverage = checksum.coverage
            db.execute(
                "INSERT INTO checksum_results "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    record.identifier,
                    checksum.fingerprint,
                    checksum.track_number,
                    checksum.definition.algorithm,
                    checksum.definition.zero_samples,
                    checksum.definition.pcm_format,
                    checksum.purpose,
                    checksum.value,
                    checksum.origin,
                    checksum.run_id,
                    checksum.presence,
                    coverage.disc_toc if coverage else None,
                    coverage.start_frame if coverage else None,
                    coverage.frame_count if coverage else None,
                    coverage.read_offset_frames if coverage else None,
                    coverage.processing if coverage else None,
                    coverage.complete if coverage else None,
                ),
            )

        db.execute("DELETE FROM metadata_tags WHERE disc_id=?", (record.identifier,))
        for number, values in (
            (0, record.tags),
            *((t.number, t.tags) for t in record.tracks),
        ):
            db.executemany(
                "INSERT INTO metadata_tags VALUES(?,?,?,?,?)",
                (
                    (record.identifier, number, position, key, value)
                    for position, (key, value) in enumerate(values)
                ),
            )

        for position, art in enumerate(record.artwork):
            existing = db.execute(
                "SELECT media_type FROM artwork WHERE digest=?", (art.digest,)
            ).fetchone()
            if existing is not None and existing["media_type"] != art.media_type:
                raise ValueError("Artwork media type conflicts with the stored content")

            db.execute(
                "INSERT INTO artwork(digest,media_type,data) VALUES(?,?,?) "
                "ON CONFLICT(digest) DO NOTHING",
                (art.digest, art.media_type, art.data),
            )
            db.execute(
                "INSERT INTO disc_artwork VALUES(?,?,?,?)",
                (record.identifier, art.digest, art.role, position),
            )
