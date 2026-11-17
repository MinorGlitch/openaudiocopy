"""Completed extraction dialogs must not open results during window teardown."""

from collections.abc import Iterator
from pathlib import Path
from unittest.mock import Mock

import pytest
from outputs.helpers import image_drive
from PySide6.QtCore import QCoreApplication, QEvent
from pytestqt.qtbot import QtBot
from shiboken6 import isValid

from openaudiocopy.core.jobs.model import JobPhase
from openaudiocopy.preferences import Preferences
from openaudiocopy.ui.main_window import MainWindow
from openaudiocopy.ui.workflows.engine_extraction import EngineExtractionDialog


@pytest.fixture
def extraction_window(qtbot: QtBot, tmp_path: Path) -> Iterator[MainWindow]:
    settings = Preferences(tmp_path / "current.cfg")
    settings.update(
        {
            "drive/offset/accuraterip": False,
            "general/show_status": True,
        }
    )
    window = MainWindow(settings=settings, library_path=tmp_path / "library.sqlite3")
    window.controller.load_drive(image_drive())
    window.show()

    # These tests deliberately destroy the window before normal QtBot teardown.
    try:
        yield window
    finally:
        if isValid(window):
            window.close()
            qtbot.waitUntil(lambda: not window.isVisible(), timeout=10000)
            window.deleteLater()
            QCoreApplication.sendPostedEvents(window, QEvent.Type.DeferredDelete)


@pytest.mark.parametrize("dismiss_first", [False, True])
@pytest.mark.parametrize("destroy_before_delivery", [False, True])
def test_shutdown_does_not_construct_deferred_extraction_results(
    qtbot: QtBot,
    extraction_window: MainWindow,
    monkeypatch: pytest.MonkeyPatch,
    dismiss_first: bool,
    destroy_before_delivery: bool,
) -> None:
    window = extraction_window
    window.controller.execute("test_tracks")
    dialog = window.active_dialog
    assert isinstance(dialog, EngineExtractionDialog)
    qtbot.waitUntil(
        lambda: dialog.job_result is not None and not window.controller.engine.busy,
        timeout=10000,
    )
    assert dialog.job_result is not None
    assert dialog.job_result.phase == JobPhase.COMPLETED

    results = Mock(side_effect=AssertionError("Results opened during shutdown"))
    monkeypatch.setattr(
        "openaudiocopy.ui.extraction_controller.EngineResultsDialog", results
    )

    if dismiss_first:
        dialog.accept()
    assert window.close()
    assert window.active_dialog is None

    if destroy_before_delivery:
        window.deleteLater()
        QCoreApplication.sendPostedEvents(window, QEvent.Type.DeferredDelete)
        assert not isValid(window)

    QCoreApplication.processEvents()
    results.assert_not_called()
