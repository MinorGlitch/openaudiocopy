"""Retain virtual selection while real saved encoder cleanup owns the workspace."""

import json
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path
from threading import Event

import pytest
from encoding.test_restart_verifier import _CRASH_BEFORE_CLEANUP
from pytestqt.qtbot import QtBot

from openaudiocopy.demo.catalog import Scenario
from openaudiocopy.encoding.maintenance import QueueMaintenance
from openaudiocopy.encoding.queue import EncodingQueue
from openaudiocopy.external.http import HttpxTransport
from openaudiocopy.preferences import Preferences
from openaudiocopy.ui.main_window import MainWindow


def _pending_cleanup(root: Path) -> dict:
    result = subprocess.run(
        [sys.executable, "-c", _CRASH_BEFORE_CLEANUP, str(root)], timeout=30
    )
    assert result.returncode == 74
    # Backup includes the committed WAL left by the deliberately terminated process.
    with (
        closing(sqlite3.connect(root / "queue.sqlite3")) as source,
        closing(sqlite3.connect(root / "encoding.sqlite3")) as destination,
    ):
        source.backup(destination)
        (raw,) = destination.execute(
            "SELECT document FROM publications WHERE id LIKE 'replace:%'"
        ).fetchone()
    return json.loads(raw)


@pytest.mark.parametrize("outcome", ["complete", "changed_output", "close"])
def test_startup_virtual_selection_waits_for_saved_encoder_cleanup(
    tmp_path: Path,
    qtbot: QtBot,
    monkeypatch: pytest.MonkeyPatch,
    outcome: str,
) -> None:
    document = _pending_cleanup(tmp_path)
    outputs = {
        Path(item["destination"]): Path(item["destination"]).read_bytes()
        for item in document["items"]
    }
    if outcome == "changed_output":
        selected = next(iter(outputs))
        outputs[selected] = b"An unrelated output change"
        selected.write_bytes(outputs[selected])

    entered, release = Event(), Event()
    finish = QueueMaintenance.finish

    def delayed(self: QueueMaintenance, identifier: str) -> None:
        entered.set()
        if not release.wait(10):
            raise TimeoutError("Test did not release saved encoder cleanup")
        finish(self, identifier)

    def network_forbidden(*_args: object, **_kwargs: object) -> None:
        pytest.fail("Virtual startup attempted a live request")

    monkeypatch.setattr(QueueMaintenance, "finish", delayed)
    monkeypatch.setattr(HttpxTransport, "send", network_forbidden)
    window = MainWindow(settings=Preferences(tmp_path / "current.cfg"))
    qtbot.addWidget(window)
    controller = window.controller
    normal = controller.workspaces.current
    try:
        qtbot.waitUntil(entered.is_set)
        assert controller.workspaces.busy
        # Exercise startup before the owner's next activity poll, including a task
        # which finishes before that poll can observe its busy state.
        controller.workspaces.timer.stop()
        controller.load_virtual("quick", Scenario.CLEAN)
        assert controller.virtual_workspace is None
        assert controller.workspaces.current is normal
        assert Path(document["staging"]).is_dir()
        assert not normal.encoders.closed

        if outcome == "close":
            window.close()
            assert window.closing
            assert not controller.workspaces.closed
            release.set()
            qtbot.waitUntil(lambda: controller.workspaces.closed, timeout=10000)
            assert controller.virtual_workspace is None
            assert Path(document["staging"]).is_dir()
            assert Path(document["cleanup_source"]).exists()
        else:
            release.set()
            qtbot.waitUntil(lambda: controller.virtual_workspace is not None)
            assert controller.virtual_workspace is not None
            assert controller.virtual_workspace.album.key == "quick"
            virtual = controller.workspaces.current
            assert virtual.directory == (tmp_path / "virtual-workspace").resolve()
            assert virtual.encoders is not normal.encoders
            assert virtual.extractions is not normal.extractions
            assert virtual.encoders.snapshots() == ()
            assert not normal.encoders.closed
            if outcome == "complete":
                assert not Path(document["staging"]).exists()
                assert not Path(document["cleanup_source"]).exists()
                assert not normal.encoders.maintenance.pending()
            else:
                assert Path(document["staging"]).is_dir()
                assert Path(document["cleanup_source"]).exists()
                assert normal.encoders.maintenance.pending()[0][2]

        assert outputs == {path: path.read_bytes() for path in outputs}
    finally:
        release.set()
        window.close()
        qtbot.waitUntil(lambda: controller.workspaces.closed, timeout=10000)

    if outcome == "close":
        queue = EncodingQueue(database=tmp_path / "encoding.sqlite3")
        try:
            qtbot.waitUntil(lambda: not queue.busy)
            assert not queue.maintenance.pending()
            assert not Path(document["staging"]).exists()
            assert outputs == {path: path.read_bytes() for path in outputs}
        finally:
            queue.close()
