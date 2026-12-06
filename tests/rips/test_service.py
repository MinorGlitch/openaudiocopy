import os
import shutil
import subprocess
import sys
from pathlib import Path
from threading import Event

import pytest
from PySide6.QtCore import Qt
from pytestqt.qtbot import QtBot
from support.ctdb_repair import ORIGINAL, damage
from support.rips import client, image, read, wave_file

from openaudiocopy.application.rips.model import Progress, RipCheck, RipInput
from openaudiocopy.application.rips.prepare import prepare_rip
from openaudiocopy.application.rips.repair import RipRepair
from openaudiocopy.application.rips.report import report_text
from openaudiocopy.application.rips.service import RipService
from openaudiocopy.application.rips.store import RipStore
from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.models.verification import VerificationStatus
from openaudiocopy.external.http import HttpxTransport
from openaudiocopy.external.resources import FetchMode
from openaudiocopy.outputs import replacement
from openaudiocopy.preferences import Preferences
from openaudiocopy.ui.main_window import MainWindow
from openaudiocopy.ui.workflows.verify_rips import VerifyRipsDialog


@pytest.mark.parametrize("tracks", (False, True))
def test_verify_repair_and_reopen(tmp_path: Path, tracks: bool) -> None:
    if tracks:
        data = damage()
        paths = (
            wave_file(tmp_path / "1.wav", data[: 20 * 2352]),
            wave_file(tmp_path / "2.wav", data[20 * 2352 :]),
        )
        request = RipInput(paths, tracks_confirmed=True)
    else:
        request = RipInput((image(tmp_path, damage()),))
    token = CancellationToken()
    store = RipStore(tmp_path / "jobs.sqlite3")
    service = RipService(store, client(tmp_path))
    identifier = store.add(request)
    checked = service.check(identifier, FetchMode.ONLINE, token)
    assert checked is not None
    assert checked.result.ctdb.status == VerificationStatus.MISMATCH
    original_bytes = [f.source.path.read_bytes() for f in checked.plan.files]
    proposal = service.assess(identifier, 42, FetchMode.ONLINE, token)
    assert [f.source.path.read_bytes() for f in checked.plan.files] == original_bytes
    service.apply(identifier, proposal, FetchMode.OFFLINE, token)
    record = store.record(identifier)
    assert record["status"] == "Repaired", record
    assert record["report"]["ctdb"]["status"] == "Mismatched"
    assert record["report"]["repair"]["after"]["ctdb"]["status"] == "Verified"
    assert b"".join(read(f.source.path) for f in checked.plan.files) == ORIGINAL
    assert "Copy OK" not in report_text(record["report"])
    assert not list(tmp_path.glob(".oac-rip-repair-*"))
    store.close()
    store = RipStore(tmp_path / "jobs.sqlite3")
    assert store.record(identifier)["status"] == "Repaired"
    assert store.resume_publication(identifier, token)
    store.close()


def test_confirm_order_and_whole_sectors(tmp_path: Path) -> None:
    path = wave_file(tmp_path / "a.wav", ORIGINAL)
    with pytest.raises(ValueError, match="Confirm"):
        prepare_rip(RipInput((path,)), CancellationToken())
    wave_file(path, ORIGINAL[:-4])
    with pytest.raises(ValueError, match="whole CD sector"):
        prepare_rip(RipInput((path,), tracks_confirmed=True), CancellationToken())


def test_changed_inputs_are_not_reaccepted_after_restart(tmp_path: Path) -> None:
    cue = image(tmp_path, ORIGINAL)
    store = RipStore(tmp_path / "jobs.sqlite3")
    service = RipService(store, client(tmp_path))
    identifier = store.add(RipInput((cue,)))
    service.check(identifier, FetchMode.ONLINE, CancellationToken())
    store.close()
    wave_file(tmp_path / "image.wav", damage())
    store = RipStore(tmp_path / "jobs.sqlite3")
    service = RipService(store, client(tmp_path))
    with pytest.raises(ValueError, match="changed"):
        service.check(identifier, FetchMode.OFFLINE, CancellationToken())
    store.close()


def test_cancelled_verification_is_resumable(tmp_path: Path) -> None:
    cue = image(tmp_path, ORIGINAL)
    store = RipStore(tmp_path / "jobs.sqlite3")
    service = RipService(store, client(tmp_path))
    identifier = store.add(RipInput((cue,)))
    token = CancellationToken()

    def progress(stage: str, done: int, total: int) -> None:
        if stage.startswith("Verifying"):
            token.cancel()

    with pytest.raises(JobCancelled):
        service.check(identifier, FetchMode.ONLINE, token, progress)
    assert store.record(identifier)["status"] == "Cancelled"
    store.close()
    store = RipStore(tmp_path / "jobs.sqlite3")
    service = RipService(store, client(tmp_path))
    checked = service.check(identifier, FetchMode.OFFLINE, CancellationToken())
    assert (
        checked is not None
        and checked.result.ctdb.status == VerificationStatus.VERIFIED
    )
    store.close()


def reviewed(root: Path) -> tuple[RipService, str, RipRepair]:
    data = damage()
    paths = (
        wave_file(root / "1.wav", data[: 20 * 2352]),
        wave_file(root / "2.wav", data[20 * 2352 :]),
    )
    store = RipStore(root / "jobs.sqlite3")
    service = RipService(store, client(root))
    identifier = store.add(RipInput(paths, tracks_confirmed=True))
    proposal = service.assess(identifier, 42, FetchMode.ONLINE, CancellationToken())
    return service, identifier, proposal


def test_cancellation_after_first_replacement_rolls_back_and_resumes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service, identifier, proposal = reviewed(tmp_path)
    token = CancellationToken()
    original_rename = os.rename

    def rename(source: Path, destination: Path) -> None:
        original_rename(source, destination)
        if Path(destination).name == "1.wav":
            token.cancel()

    with monkeypatch.context() as patch:
        patch.setattr(replacement.os, "rename", rename)
        with pytest.raises(JobCancelled):
            service.apply(identifier, proposal, FetchMode.OFFLINE, token)

    assert read(tmp_path / "1.wav") + read(tmp_path / "2.wav") == damage()
    assert service.store.record(identifier)["status"] == "Cancelled"
    assert service.check(identifier, FetchMode.OFFLINE, CancellationToken()) is None
    assert read(tmp_path / "1.wav") + read(tmp_path / "2.wav") == ORIGINAL
    service.store.close()


def test_cleanup_failure_keeps_published_report_and_can_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service, identifier, proposal = reviewed(tmp_path)

    def denied(path: Path) -> None:
        raise PermissionError("Injected cleanup failure")

    with monkeypatch.context() as patch:
        patch.setattr(replacement.shutil, "rmtree", denied)
        service.apply(identifier, proposal, FetchMode.OFFLINE, CancellationToken())

    record = service.store.record(identifier)
    assert record["status"] == "Repaired"
    assert record["report"]["repair"]["status"] == "Published"
    assert "cleanup needs attention" in record["error"]
    assert read(tmp_path / "1.wav") + read(tmp_path / "2.wav") == ORIGINAL
    assert service.check(identifier, FetchMode.OFFLINE, CancellationToken()) is None
    assert service.store.record(identifier)["error"] == ""
    assert not list(tmp_path.glob(".oac-rip-repair-*"))
    service.store.close()


@pytest.mark.process
@pytest.mark.parametrize("stage", ("registered", "first-file", "committed", "cleanup"))
def test_remove_after_process_termination_keeps_the_correct_audio(
    tmp_path: Path, stage: str
) -> None:
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join(
        (str(Path("src").resolve()), str(Path("tests").resolve()))
    )
    result = subprocess.run(
        [sys.executable, "-m", "rips.restart_child", str(tmp_path), stage],
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 71, result.stdout + result.stderr

    store = RipStore(tmp_path / "jobs.sqlite3")
    identifier = store.records()[0]["id"]
    store.remove(identifier, CancellationToken())
    expected = ORIGINAL if stage in ("committed", "cleanup") else damage()
    assert read(tmp_path / "1.wav") + read(tmp_path / "2.wav") == expected
    assert not store.summaries()
    assert not list(tmp_path.glob(".oac-rip-repair-*"))
    store.close()


def test_batch_keeps_success_when_neighboring_jobs_fail(tmp_path: Path) -> None:
    cue = image(tmp_path, ORIGINAL)
    store = RipStore(tmp_path / "jobs.sqlite3")
    service = RipService(store, client(tmp_path))
    ids = tuple(
        store.add(RipInput((path,)))
        for path in (tmp_path / "missing.cue", cue, tmp_path / "also-missing.cue")
    )
    service.check_many(ids, FetchMode.ONLINE, CancellationToken())

    assert [store.record(identifier)["status"] for identifier in ids] == [
        "Needs attention",
        "Checked",
        "Needs attention",
    ]
    assert store.record(ids[1])["report"]["ctdb"]["status"] == "Verified"
    store.close()


def test_menu_without_drive_and_virtual_queue_isolation(
    tmp_path: Path, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    def forbidden(*args: object, **kwargs: object) -> None:
        raise AssertionError("Public network was contacted")

    monkeypatch.setattr(HttpxTransport, "send", forbidden)
    window = MainWindow(settings=Preferences(tmp_path / "current.cfg"))
    qtbot.addWidget(window)
    window.show()
    action = window.menus.actions["verify_rips"]
    assert action.isEnabled()
    assert window.controller.audio_drive is None
    action.trigger()
    real = window.document_windows[-1]
    assert isinstance(real, VerifyRipsDialog)
    assert real.windowModality() == Qt.WindowModality.NonModal
    assert window.active_dialog is None
    action.trigger()
    assert window.document_windows == [real]
    real.service.store.add(RipInput((tmp_path / "real.cue",)))
    real.reject()

    window.controller.load_virtual("quick")
    workspace = window.controller.virtual_workspace
    assert workspace is not None
    action.trigger()
    virtual = window.document_windows[-1]
    assert isinstance(virtual, VerifyRipsDialog)
    assert not virtual.service.store.summaries()
    assert virtual.offline.isChecked()
    source = window.controller.audio_drive
    assert source is not None
    window.disc_removed(source.layout.media_id)
    assert virtual.isVisible()
    virtual.add_demo()
    qtbot.waitUntil(lambda: not virtual.busy, timeout=15000)
    identifier = virtual.service.store.summaries()[0]["id"]
    assert (
        virtual.service.store.request(identifier)
        .paths[0]
        .is_relative_to(workspace.library_path.parent)
    )
    virtual.offline.setChecked(False)
    virtual.verify()
    qtbot.waitUntil(lambda: not virtual.busy, timeout=15000)
    assert virtual.service.store.record(identifier)["status"] == "Checked"
    virtual.reject()
    # The window closes once its own worker has settled.
    qtbot.waitUntil(lambda: virtual not in window.document_windows, timeout=15000)

    # Leaving the virtual workspace waits until its work has settled.
    qtbot.waitUntil(lambda: not window.controller.workspaces.busy, timeout=15000)
    window.controller.clear_disc()
    # Clearing waits for playback that is still stopping, then leaves.
    qtbot.waitUntil(lambda: window.controller.virtual_workspace is None, timeout=15000)
    action.trigger()
    real = window.document_windows[-1]
    assert isinstance(real, VerifyRipsDialog)
    assert len(real.service.store.summaries()) == 1
    assert real.service.store.summaries()[0]["name"] == "real.cue"
    real.reject()
    window.close()


def test_main_window_close_waits_for_worker_before_closing_store(
    tmp_path: Path, qtbot: QtBot
) -> None:
    window = MainWindow(settings=Preferences(tmp_path / "current.cfg"))
    qtbot.addWidget(window)
    window.show()
    window.menus.actions["verify_rips"].trigger()
    dialog = window.document_windows[-1]
    assert isinstance(dialog, VerifyRipsDialog)
    identifier = dialog.service.store.add(RipInput((image(tmp_path, ORIGINAL),)))
    dialog.refresh()
    entered, release = Event(), Event()
    original = dialog.service.check

    def blocked(
        identifier: str,
        mode: FetchMode,
        cancel: CancellationToken,
        progress: Progress = lambda *_: None,
    ) -> RipCheck | None:
        entered.set()
        assert release.wait(5)
        return original(identifier, mode, cancel, progress)

    dialog.service.check = blocked
    dialog.verify()
    qtbot.waitUntil(entered.is_set)
    try:
        window.close()
        assert window.isVisible()
        assert dialog.busy
        assert dialog.service.store.record(identifier)["status"] == "Queued"
    finally:
        release.set()
    qtbot.waitUntil(lambda: not window.isVisible(), timeout=10000)

    store = RipStore(tmp_path / "app-data" / "saved-rips.sqlite3")
    assert store.record(identifier)["status"] == "Cancelled"
    store.close()


def test_stale_repair_inputs_mark_the_saved_result_for_attention(
    tmp_path: Path,
) -> None:
    service, identifier, proposal = reviewed(tmp_path)
    wave_file(tmp_path / "1.wav", ORIGINAL[: 20 * 2352])

    with pytest.raises(ValueError, match="changed"):
        service.apply(identifier, proposal, FetchMode.OFFLINE, CancellationToken())

    record = service.store.record(identifier)
    assert record["status"] == "Needs attention"
    assert "changed" in record["error"]
    service.store.close()


def test_backup_cleanup_failure_does_not_describe_published_audio_as_prepared(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service, identifier, proposal = reviewed(tmp_path)
    remove_tree = shutil.rmtree

    def denied(path: Path, ignore_errors: bool = False) -> None:
        if (Path(path) / "rollback" / "0").exists():
            raise PermissionError("Injected rollback-backup cleanup failure")
        remove_tree(path, ignore_errors=ignore_errors)

    with monkeypatch.context() as patch:
        patch.setattr(replacement.shutil, "rmtree", denied)
        service.apply(identifier, proposal, FetchMode.OFFLINE, CancellationToken())

    assert read(tmp_path / "1.wav") + read(tmp_path / "2.wav") == ORIGINAL
    record = service.store.record(identifier)
    assert record["status"] == "Repaired"
    assert record["report"]["repair"]["status"] == "Published"
    assert "cleanup needs attention" in record["error"]
    service.store.close()


def test_unavailable_work_volume_retains_unfinished_cleanup_record(
    tmp_path: Path,
) -> None:
    album = tmp_path / "removable-volume" / "album"
    album.mkdir(parents=True)
    store = RipStore(tmp_path / "jobs.sqlite3")
    identifier = store.add(RipInput((album / "album.cue",)))
    staging = album / ".oac-rip-repair-example"
    staging.mkdir()
    (staging / "00.wav").write_bytes(b"unfinished corrected audio")
    stat = staging.stat()
    record = store.record(identifier)
    record["working"] = {
        "path": str(staging),
        "identity": [stat.st_dev, stat.st_ino],
    }
    record["status"] = "Interrupted"
    store.save(record)
    unavailable = tmp_path / "detached-volume"
    album.parent.rename(unavailable)

    with pytest.raises(FileNotFoundError, match="unavailable"):
        store.cleanup_work(identifier)

    assert store.record(identifier)["working"] == record["working"]
    unavailable.rename(album.parent)
    store.cleanup_work(identifier)
    assert not staging.exists()
    store.close()
