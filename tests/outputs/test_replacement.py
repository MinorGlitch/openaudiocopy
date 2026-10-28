"""Partial publication rolls back; cancellation cannot strand mixed outputs."""

import os
from pathlib import Path

import pytest

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.outputs.replacement import Replacement, file_sha256, replace_outputs


@pytest.mark.parametrize("failure", ["io", "cancel"])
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

    original_replace = os.replace
    calls = 0

    def fail_once(source: Path, target: Path) -> None:
        nonlocal calls
        calls += 1
        if calls == 2 and failure == "io":
            raise OSError("second output cannot be replaced")
        original_replace(source, target)
        if calls == 1 and failure == "cancel":
            cancel.cancel()

    monkeypatch.setattr(os, "replace", fail_once)
    with pytest.raises((OSError, JobCancelled)):
        replace_outputs(tuple(items), stage, cancel)
    for index, item in enumerate(items):
        assert item.destination.read_bytes() == f"original {index}".encode()
