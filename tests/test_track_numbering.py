"""Continuation remembers discs, not extraction completion or selection."""

import json
from pathlib import Path

import pytest

from openaudiocopy.application.track_numbering import (
    MAX_FIRST_TRACK,
    MAX_LAST_TRACK,
    TrackNumbering,
)
from openaudiocopy.persistence.documents import document_header


def test_disc_changes_edits_and_restart(tmp_path: Path) -> None:
    path = tmp_path / "track-numbering.json"
    history = TrackNumbering(path)
    history.remember("first-disc", 6)
    assert history.next_number is None
    history.remember("first-disc", 15)
    assert history.next_number is None

    history.remember("second-disc", 6)
    assert history.next_number == 16
    history.remember("second-disc", 21)
    history.remember("second-disc", 21)
    assert history.next_number == 16

    restored = TrackNumbering(path)
    restored.remember("third-disc", 12)
    assert restored.next_number == 22
    assert not restored.error


@pytest.mark.parametrize(
    ("last", "expected"),
    [
        (MAX_FIRST_TRACK - 1, MAX_FIRST_TRACK),
        (MAX_FIRST_TRACK, None),
        (MAX_LAST_TRACK, None),
    ],
)
def test_continuation_never_wraps_at_number_limit(
    tmp_path: Path, last: int, expected: int | None
) -> None:
    history = TrackNumbering(tmp_path / "track-numbering.json")
    history.remember("first-disc", last)
    history.remember("second-disc", 6)
    assert history.next_number == expected


@pytest.mark.parametrize("last", [True, 0, -1, MAX_LAST_TRACK + 1, "6"])
def test_malformed_history_is_not_overwritten(tmp_path: Path, last: object) -> None:
    path = tmp_path / "track-numbering.json"
    original = json.dumps({**document_header("track-numbering"), "last_track": last})
    path.write_text(original)
    history = TrackNumbering(path)
    history.remember("new-disc", 6)
    assert history.error
    assert history.next_number is None
    assert path.read_text() == original


def test_failed_write_does_not_advance_history(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "track-numbering.json"
    history = TrackNumbering(path)
    history.remember("first-disc", 6)
    original = path.read_bytes()

    def fail(_files: object) -> None:
        raise OSError("Disk is full")

    monkeypatch.setattr("openaudiocopy.application.track_numbering.save_group", fail)
    history.remember("second-disc", 12)
    assert "Disk is full" in history.error
    assert history.next_number is None
    assert history.last == 6
    assert history.disc == "first-disc"
    assert path.read_bytes() == original
