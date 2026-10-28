"""Closing a loader must wait for its child detection worker to stop."""

from pathlib import Path
from threading import Event

from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import QApplication
from pytestqt.qtbot import QtBot

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.devices.hardware import HardwareService
from openaudiocopy.devices.hardware.detection.store import CapabilityStore
from openaudiocopy.ui.workflows.hardware import HardwareDialog

from ..cache_fakes import CachedBackend
from .test_store_strategy import record_for


def test_loader_close_waits_for_child_detection(qtbot: QtBot, tmp_path: Path) -> None:
    backend = CachedBackend()
    service = HardwareService(backend)
    store = CapabilityStore(tmp_path)
    parent = HardwareDialog(service, store=store)
    qtbot.addWidget(parent)
    qtbot.waitUntil(lambda: not parent.busy and parent.load_button.isEnabled())
    parent.features_button.click()
    qtbot.waitUntil(lambda: parent.features_dialog is not None)
    child = parent.features_dialog
    assert child is not None

    parent_results: list[int] = []
    parent.finished.connect(parent_results.append)
    started, finish = Event(), Event()

    def blocked(token: CancellationToken) -> object:
        started.set()
        finish.wait(3)
        token.check()
        return record_for(backend).detection

    child.runner.start(blocked)
    thread = child.runner._thread
    assert thread is not None and started.wait(1)
    event = QCloseEvent()
    try:
        parent.closeEvent(event)
        assert not event.isAccepted()
        assert thread.token.cancelled
        assert not parent_results
    finally:
        finish.set()
        assert thread.wait(1000)
        QApplication.processEvents()
        if child.isVisible():
            child.reject()

    qtbot.waitUntil(lambda: not parent.busy)
    assert parent_results == [0]
