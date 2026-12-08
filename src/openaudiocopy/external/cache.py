"""Disposable response cache, independent of the native music library."""

import hashlib
import math
import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from .http import Response


@dataclass(frozen=True, slots=True)
class CachedResponse:
    response: Response
    stored_at: float


class ResponseCache:
    """Atomic entries keyed by provider namespace and request identity.

    GET normally uses its URL; POST includes its body digest. Providers with
    credentials supply a separate key that omits secrets and isolates accounts.

    Connections belong to each call, so Qt workers never share SQLite handles.
    Eviction bounds retained bodies to 64 MiB and entries to 512. SQLite reuses
    freed pages; its file may retain that high-water size.
    """

    def __init__(self, path: Path) -> None:
        self.path = path

    def _connect(self) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(self.path, timeout=0.25)
        db.execute(
            "CREATE TABLE IF NOT EXISTS responses ("
            "namespace TEXT, url TEXT, status INTEGER, body BLOB, "
            "stored REAL, digest TEXT, PRIMARY KEY(namespace, url))"
        )
        return db

    def load(self, namespace: str, url: str, max_bytes: int) -> CachedResponse | None:
        db = self._connect()
        try:
            row = db.execute(
                "SELECT status, body, stored, digest FROM responses "
                "WHERE namespace=? AND url=? AND length(body)<=?",
                (namespace, url, max_bytes),
            ).fetchone()
        finally:
            db.close()
        if row is None:
            return None
        status, body, stored, digest = row
        if (
            status not in (200, 404)
            or not isinstance(body, bytes)
            or not isinstance(stored, (float, int))
            or not math.isfinite(stored)
            or hashlib.sha256(body).hexdigest() != digest
        ):
            return None
        return CachedResponse(Response(status, body), float(stored))

    def save(self, namespace: str, url: str, entry: CachedResponse) -> None:
        self.save_many(((namespace, url, entry),))

    def save_many(self, entries: Iterable[tuple[str, str, CachedResponse]]) -> None:
        """Store several responses in one transaction, then evict once.

        Each commit flushes the file to disk, which on Windows takes tens of
        milliseconds, so a batch costs one flush instead of one per response.
        """
        rows = []
        for namespace, url, entry in entries:
            response = entry.response
            if (
                response.status not in (200, 404)
                or len(response.body) > 32 * 1024 * 1024
            ):
                raise ValueError(
                    "Only bounded successful or absent responses are cached"
                )
            rows.append(
                (
                    namespace,
                    url,
                    response.status,
                    response.body,
                    entry.stored_at,
                    hashlib.sha256(response.body).hexdigest(),
                )
            )
        if not rows:
            return

        db = self._connect()
        try:
            with db:
                db.executemany(
                    "INSERT OR REPLACE INTO responses VALUES (?, ?, ?, ?, ?, ?)", rows
                )
                self._evict(db)
        finally:
            db.close()

    @staticmethod
    def _evict(db: sqlite3.Connection) -> None:
        """Keep the newest 512 entries and at most 64 MiB of bodies."""
        stored = db.execute(
            "SELECT namespace, url, length(body) FROM responses "
            "ORDER BY stored DESC, namespace, url"
        ).fetchall()
        size = 0
        for index, (provider, address, length) in enumerate(stored):
            size += length
            if index >= 512 or size > 64 * 1024 * 1024:
                db.execute(
                    "DELETE FROM responses WHERE namespace=? AND url=?",
                    (provider, address),
                )
