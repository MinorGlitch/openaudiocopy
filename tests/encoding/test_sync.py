"""Durable publication must flush writable handles without changing file data."""

import errno
import os
from pathlib import Path

import pytest

from openaudiocopy.encoding.artifacts import sync_file


def test_sync_preserves_data_with_a_writable_handle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "working.pcm"
    expected = bytes(range(256))
    path.write_bytes(expected)
    before = path.stat()
    fsync = os.fsync
    flushed = []

    def require_write_access(descriptor: int) -> None:
        # A zero-byte write rejects read-only descriptors on Unix too.
        os.write(descriptor, b"")
        fsync(descriptor)
        flushed.append(descriptor)

    monkeypatch.setattr(os, "fsync", require_write_access)
    sync_file(path)

    assert len(flushed) == 1
    assert path.read_bytes() == expected
    assert path.stat().st_ino == before.st_ino


def test_sync_propagates_storage_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "working.pcm"
    path.write_bytes(b"retained audio")

    def fail(descriptor: int) -> None:
        raise OSError(errno.EIO, "Storage flush failed")

    monkeypatch.setattr(os, "fsync", fail)

    with pytest.raises(OSError, match="Storage flush failed"):
        sync_file(path)

    assert path.read_bytes() == b"retained audio"


def test_sync_does_not_create_missing_files(tmp_path: Path) -> None:
    path = tmp_path / "missing.pcm"

    with pytest.raises(FileNotFoundError):
        sync_file(path)

    assert not path.exists()
