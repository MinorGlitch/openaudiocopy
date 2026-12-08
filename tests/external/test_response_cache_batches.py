"""Several responses are cached in one transaction, with the usual bounds."""

import sqlite3
from pathlib import Path

import pytest

from openaudiocopy.external.cache import CachedResponse, ResponseCache
from openaudiocopy.external.http import Response


def entry(body: bytes, stored: float) -> CachedResponse:
    return CachedResponse(Response(200, body), stored)


def test_a_batch_is_stored_in_one_commit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache = ResponseCache(tmp_path / "cache.sqlite3")
    statements: list[str] = []
    connect = sqlite3.connect

    def traced(*args: object, **kwargs: object) -> sqlite3.Connection:
        db = connect(*args, **kwargs)  # pyrefly: ignore [no-matching-overload]
        db.set_trace_callback(statements.append)
        return db

    monkeypatch.setattr(sqlite3, "connect", traced)
    cache.save_many(
        ("provider", f"https://example.org/{n}", entry(bytes([n]), n))
        for n in range(50)
    )

    assert statements.count("COMMIT") == 1
    loaded = cache.load("provider", "https://example.org/7", 1024)
    assert loaded is not None and loaded.response.body == bytes([7])


def test_a_batch_keeps_the_newest_512_entries(tmp_path: Path) -> None:
    cache = ResponseCache(tmp_path / "cache.sqlite3")

    cache.save_many(
        ("provider", f"https://example.org/{n}", entry(b"x", float(n)))
        for n in range(600)
    )

    assert cache.load("provider", "https://example.org/87", 1024) is None
    assert cache.load("provider", "https://example.org/88", 1024) is not None
    assert cache.load("provider", "https://example.org/599", 1024) is not None


def test_an_unbounded_response_in_a_batch_stores_nothing(tmp_path: Path) -> None:
    cache = ResponseCache(tmp_path / "cache.sqlite3")
    failed = CachedResponse(Response(500, b"error"), 1.0)

    with pytest.raises(ValueError, match="bounded"):
        cache.save_many(
            (
                ("provider", "https://example.org/ok", entry(b"ok", 1.0)),
                ("provider", "https://example.org/failed", failed),
            )
        )

    assert cache.load("provider", "https://example.org/ok", 1024) is None
