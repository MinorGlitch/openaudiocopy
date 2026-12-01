"""Worker lifecycle tests use malformed synthetic files, never personal input."""

import hashlib
import subprocess
import threading
from pathlib import Path

import pytest

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.models.encoding import OutputPreset
from openaudiocopy.importing import database
from openaudiocopy.importing.model import DriveCandidate, ProfileImport
from openaudiocopy.importing.profiles import (
    commit_profile,
    read_profile,
    target_fingerprint,
)
from openaudiocopy.preferences import Preferences, ProfileStore
from openaudiocopy.preferences.cfg import load_profile, save_profile
from openaudiocopy.preferences.model import DrivePreset, Profile, SettingsSnapshot


def test_profile_import_is_partial_native_and_keeps_source_unchanged(
    tmp_path: Path,
) -> None:
    source = Path(__file__).parent / "fixtures/eac/fresh-typed.cfw"
    digest = hashlib.sha256(source.read_bytes()).digest()
    preferences = Preferences(tmp_path / "current.cfg")
    preferences.update({}, outputs=(OutputPreset(executable="/existing/encoder"),))
    store = ProfileStore(tmp_path / "profiles", preferences)
    incoming = read_profile(source)
    commit_profile(
        store,
        "Imported",
        preferences.snapshot,
        incoming,
        list(incoming.settings.values),
        (),
    )
    result = load_profile(tmp_path / "profiles/Imported.cfg")

    assert result.outputs[0].executable == "/existing/encoder"

    assert "editor/general/undo_path" not in incoming.settings.values
    assert "editor/general/undo_path" not in result.settings.values
    assert any(note.field == "UndoPath" for note in incoming.notes)
    assert "editor/general/undo_path" not in preferences.snapshot.resolved()
    assert hashlib.sha256(source.read_bytes()).digest() == digest


def test_profile_overwrite_requires_matching_reviewed_file(tmp_path: Path) -> None:
    preferences = Preferences()
    store = ProfileStore(tmp_path, preferences)
    store.save("Existing")
    incoming = ProfileImport(SettingsSnapshot({"general/beep": True}), (), ())

    with pytest.raises(ValueError, match="changed"):
        commit_profile(
            store, "Existing", preferences.snapshot, incoming, ["general/beep"], ()
        )

    fingerprint = target_fingerprint(store, "Existing")
    commit_profile(
        store,
        "Existing",
        preferences.snapshot,
        incoming,
        ["general/beep"],
        (),
        fingerprint,
    )

    assert load_profile(tmp_path / "Existing.cfg").settings.get("general/beep")


def test_native_import_clears_foreign_drive_assignments(tmp_path: Path) -> None:
    path = tmp_path / "foreign.cfg"
    settings = SettingsSnapshot({"drive/offset/read_samples": 24})
    save_profile(
        path,
        Profile("Example", drives=(DrivePreset("Drive", settings, "foreign-device"),)),
    )
    result = read_profile(path)

    assert result.drives == (DriveCandidate("Drive", settings),)
    assert result.notes


@pytest.mark.process
def test_malformed_sdf_fails_in_child_and_cleans_up(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(database.tempfile, "tempdir", str(tmp_path))
    source = tmp_path / "bad.sdf"
    source.write_bytes(bytes(4096))

    with pytest.raises(ValueError):
        database.prepare_database(source)

    assert list(tmp_path.glob("openaudiocopy-import-*")) == []
    assert source.read_bytes() == bytes(4096)


@pytest.mark.process
def test_cancelling_stops_running_worker_and_removes_staging(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(database.tempfile, "tempdir", str(tmp_path))
    source = tmp_path / "slow.sdf"
    source.write_bytes(bytes(4096))
    token = CancellationToken()
    popen = subprocess.Popen
    children: list[subprocess.Popen[bytes]] = []

    def slow_worker(
        command: list[str],
        *,
        stdin: int,
        stdout: int,
        stderr: int,
        cwd: Path,
        creationflags: int,
    ) -> subprocess.Popen[bytes]:
        child = popen(
            [command[0], "-I", "-c", "import time; time.sleep(30)"],
            stdin=stdin,
            stdout=stdout,
            stderr=stderr,
            cwd=cwd,
            creationflags=creationflags,
        )
        children.append(child)
        threading.Timer(0.1, token.cancel).start()

        return child

    monkeypatch.setattr(database.subprocess, "Popen", slow_worker)

    with pytest.raises(JobCancelled):
        database.prepare_database(source, token)

    assert children and children[0].poll() is not None
    assert not list(tmp_path.glob("openaudiocopy-import-*"))
