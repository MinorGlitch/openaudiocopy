from pathlib import Path

from fixtures.ctdb.repair.helpers import ORIGINAL, damage
from PySide6.QtCore import QThread
from pytestqt.qtbot import QtBot

from openaudiocopy.application.rips.model import Progress, RipCheck, RipInput
from openaudiocopy.application.rips.service import RipService
from openaudiocopy.application.rips.store import RipStore
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.external.resources import FetchMode
from openaudiocopy.ui.workflows.verify_rips import TrackSetDialog, VerifyRipsDialog

from .helpers import client, image, read


def test_ui_checks_reviews_then_repairs_off_the_ui_thread(
    tmp_path: Path, qtbot: QtBot
) -> None:
    cue = image(tmp_path, damage())
    store = RipStore(tmp_path / "jobs.sqlite3")
    service = RipService(store, client(tmp_path))
    identifier = store.add(RipInput((cue,)))
    dialog = VerifyRipsDialog(service)
    qtbot.addWidget(dialog)
    dialog.show()
    threads = []
    original = service.check

    def checked(
        identifier: str,
        mode: FetchMode,
        cancel: CancellationToken,
        progress: Progress = lambda *_: None,
    ) -> RipCheck | None:
        threads.append(QThread.currentThread())
        return original(identifier, mode, cancel, progress)

    service.check = checked
    dialog.verify()
    qtbot.waitUntil(lambda: not dialog.busy, timeout=15000)
    assert store.record(identifier)["status"] == "Checked"
    assert threads[0] != dialog.thread()
    assert dialog.assess_button.isEnabled()
    assert not dialog.apply_button.isVisible()
    dialog.assess()
    qtbot.waitUntil(lambda: not dialog.busy, timeout=15000)
    assert dialog.proposal is not None, dialog.status.text()
    assert dialog.apply_button.isVisible()
    assert read(tmp_path / "image.wav") == damage()
    dialog.apply()
    qtbot.waitUntil(lambda: not dialog.busy, timeout=15000)
    assert read(tmp_path / "image.wav") == ORIGINAL
    assert store.record(identifier)["status"] == "Repaired"
    assert "Publication: Published" in dialog.details.toPlainText()
    dialog.reject()


def test_track_selection_requires_confirmation(qtbot: QtBot, tmp_path: Path) -> None:
    parent = VerifyRipsDialog(
        RipService(RipStore(tmp_path / "jobs.sqlite3"), client(tmp_path))
    )
    qtbot.addWidget(parent)
    dialog = TrackSetDialog((tmp_path / "2.wav", tmp_path / "1.wav"), parent)
    qtbot.addWidget(dialog)
    assert not dialog.request().tracks_confirmed
    dialog.confirm.setChecked(True)
    dialog.first.setValue(300)
    request = dialog.request()
    assert [p.name for p in request.paths] == ["2.wav", "1.wav"]
    assert request.first_sector == 300
    parent.reject()
