"""Partial publication rolls back; cancellation cannot strand mixed outputs."""

import os
from pathlib import Path

import pytest

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.outputs.replacement import Replacement, file_sha256, replace_outputs


# Replacing a file moves its original aside, then moves the new file in. The
# second file's two moves are the third and fourth of the group.
@pytest.mark.parametrize("failure", ["aside", "into place", "cancel"])
def test_partial_commit_restores_original_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    cancel = CancellationToken()
    stage = tmp_path / "staging"
    stage.mkdir()
    items = []
    for number in range(3):
        old = tmp_path / f"track-{number}"
        old.write_bytes(f"original {number}".encode())
        new = stage / f"new-{number}"
        new.write_bytes(f"repaired {number}".encode())
        items.append(Replacement(new, old, file_sha256(old, cancel)))

    original_rename = os.rename
    failing_move = {"aside": 3, "into place": 4}.get(failure)
    calls = 0

    def fail_once(source: Path, target: Path) -> None:
        nonlocal calls
        calls += 1
        if calls == failing_move:
            raise OSError("second output cannot be replaced")
        original_rename(source, target)
        if calls == 2 and failure == "cancel":
            cancel.cancel()

    monkeypatch.setattr(os, "rename", fail_once)
    with pytest.raises((OSError, JobCancelled)):
        replace_outputs(tuple(items), stage, cancel)
    for index, item in enumerate(items):
        assert item.destination.read_bytes() == f"original {index}".encode()
