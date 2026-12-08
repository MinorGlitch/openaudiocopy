"""Restart recovery exercises real files, codecs, and process termination."""

import sqlite3
import subprocess
import sys
from contextlib import closing
from dataclasses import replace
from pathlib import Path

import pytest
from support.encoding import PNG, decode, pcm, pcm_input, request

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.encoding.flac import FlacAdapter
from openaudiocopy.encoding.metadata import read_metadata
from openaudiocopy.encoding.model import EncodingStatus
from openaudiocopy.encoding.queue import EncodingQueue


@pytest.mark.process
@pytest.mark.parametrize(
    "stage",
    [
        "queued",
        "encoding",
        "validation",
        "prepared",
        "linked",
        "completed",
        "state",
        "cleanup",
    ],
)
def test_resume_after_process_termination(tmp_path: Path, stage: str) -> None:
    result = subprocess.run(
        [sys.executable, "-m", "tests.encoding.restart_child", str(tmp_path), stage],
        timeout=30,
    )
    assert result.returncode == 71
    queue = EncodingQueue(database=tmp_path / "encoding.sqlite3")
    try:
        (snapshot,) = queue.snapshots()
        assert snapshot.status == EncodingStatus.INTERRUPTED
        assert not queue.busy
        assert snapshot.request.tags.pictures[0].data == PNG
        queue.retry(snapshot.identifier)
        (finished,) = queue.wait((snapshot.identifier,), CancellationToken())
        assert finished.status == EncodingStatus.COMPLETE, finished.error
        assert not finished.error
        assert decode(tmp_path / "output.flac") == pcm()
        tags = read_metadata(tmp_path / "output.flac")
        assert tuple(value for key, value in tags.tags if key == "ARTIST") == (
            "First",
            "Second",
        )
        assert tags.pictures[0] == PNG
        assert not (tmp_path / ".audio/source.pcm").exists()
        assert not list(tmp_path.glob(".encode-*"))
    finally:
        queue.close()
    reopened = EncodingQueue(database=tmp_path / "encoding.sqlite3")
    try:
        assert reopened.snapshots()[0].status == EncodingStatus.COMPLETE
    finally:
        reopened.close()


def interrupted_after_placing(tmp_path: Path) -> Path:
    result = subprocess.run(
        [sys.executable, "-m", "tests.encoding.restart_child", str(tmp_path), "linked"],
        timeout=30,
    )
    assert result.returncode == 71
    return tmp_path / "output.flac"


@pytest.mark.process
def test_recovery_does_not_adopt_an_unrelated_output(tmp_path: Path) -> None:
    output = interrupted_after_placing(tmp_path)
    output.write_bytes(b"Unrelated file that took the name")
    queue = EncodingQueue(database=tmp_path / "encoding.sqlite3")
    try:
        task = queue.snapshots()[0]
        queue.retry(task.identifier)
        result = queue.wait((task.identifier,), CancellationToken())[0]
        assert result.status == EncodingStatus.FAILED
        assert output.read_bytes() == b"Unrelated file that took the name"
        assert task.request.source.path.exists()
    finally:
        queue.close()


@pytest.mark.process
def test_recovery_recognises_its_output_by_content(tmp_path: Path) -> None:
    # A copy made by a backup tool or a filesystem has another inode but the
    # validated bytes; there is nothing left to publish.
    output = interrupted_after_placing(tmp_path)
    data = output.read_bytes()
    copy = tmp_path / "copy.flac"
    copy.write_bytes(data)
    copy.replace(output)
    queue = EncodingQueue(database=tmp_path / "encoding.sqlite3")
    try:
        task = queue.snapshots()[0]
        queue.retry(task.identifier)
        result = queue.wait((task.identifier,), CancellationToken())[0]
        assert result.status == EncodingStatus.COMPLETE, result.error
        assert output.read_bytes() == data
    finally:
        queue.close()


def test_encoder_change_requires_an_explicit_new_attempt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    database = tmp_path / "jobs.sqlite3"
    queue = EncodingQueue(database=database)
    planned = request(pcm_input(tmp_path / ".audio"), tmp_path / "out.flac")
    ids = queue.submit((planned,), CancellationToken(), deferred=True)
    queue.close()
    changed = replace(planned.identity, version="Changed version")
    monkeypatch.setattr(FlacAdapter, "resolve", staticmethod(lambda *_args: changed))
    queue = EncodingQueue(database=database)
    try:
        queue.retry(ids[0])
        assert (
            queue.wait(ids, CancellationToken())[0].status
            == EncodingStatus.ENCODER_CHANGED
        )
        assert planned.source.path.exists()
        queue.retry(ids[0], accept_encoder_change=True)
        result = queue.wait(ids, CancellationToken())[0]
        assert result.status == EncodingStatus.COMPLETE, result.error
    finally:
        queue.close()
    with closing(sqlite3.connect(database)) as db, db:
        identities = db.execute(
            "SELECT identity FROM attempts ORDER BY number"
        ).fetchall()
    assert "Changed version" not in identities[0][0]
    assert "Changed version" in identities[-1][0]


def test_exclusive_lease_and_release(tmp_path: Path) -> None:
    path = tmp_path / "queue.sqlite3"
    first = EncodingQueue(database=path)
    try:
        with pytest.raises(OSError, match="already open"):
            EncodingQueue(database=path)
    finally:
        first.close()
    second = EncodingQueue(database=path)
    second.close()


def test_working_file_identifiers_are_not_limited_to_sqlite_signed_integers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    from openaudiocopy.encoding.store import JobStore

    store = JobStore()
    path = tmp_path / "working"
    device, inode = 1 << 70, (1 << 127) + 23
    monkeypatch.setattr(
        Path, "stat", lambda _path: SimpleNamespace(st_dev=device, st_ino=inode)
    )
    try:
        store.save_working("task", path)
        assert store.working("task") == (path, device, inode)
    finally:
        store.close()
