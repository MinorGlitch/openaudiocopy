from pathlib import Path
from threading import Event

import pytest
from PySide6.QtGui import QImage
from pytestqt.qtbot import QtBot

from openaudiocopy.application.tagging.model import FileResult, TagPlan, TagResult
from openaudiocopy.application.tagging.prepare import Progress
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.encoding import AudioPicture
from openaudiocopy.preferences import Preferences
from openaudiocopy.ui.main_window import MainWindow
from openaudiocopy.ui.tagging import artwork, window


def open_editor(qtbot: QtBot, file: Path) -> tuple[MainWindow, window.TagFilesDialog]:
    main = MainWindow(settings=Preferences(file.parent / "current.cfg"))
    qtbot.addWidget(main)
    main.show()
    editor = window.TagFilesDialog((file,), main.controller.settings, main)
    main.show_document_window(editor)
    qtbot.waitUntil(lambda: bool(editor.files) and not editor.busy)
    return main, editor


def test_main_window_waits_for_artwork_workers(
    qtbot: QtBot, tagged_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    main, editor = open_editor(qtbot, tagged_file)
    started = Event()
    release = Event()
    preview = artwork.thumbnail

    def slow(picture: AudioPicture) -> QImage:
        started.set()
        release.wait(3)
        return preview(picture)

    monkeypatch.setattr(artwork, "thumbnail", slow)
    editor.change_artwork()
    qtbot.waitUntil(started.is_set)
    main.close()
    assert main.isVisible()
    assert editor.busy
    release.set()
    qtbot.waitUntil(lambda: not main.isVisible())


@pytest.mark.parametrize(
    ("status", "error", "warning"),
    (
        ("Needs attention", "Originals remain in rollback folder", ""),
        ("Completed", "", "Temporary folder could not be removed"),
        ("Failed", "Destination changed since review", ""),
    ),
)
def test_problem_stops_pending_shutdown_and_keeps_details_visible(
    qtbot: QtBot,
    tagged_file: Path,
    monkeypatch: pytest.MonkeyPatch,
    status: str,
    error: str,
    warning: str,
) -> None:
    main, editor = open_editor(qtbot, tagged_file)
    editor.prepare()
    qtbot.waitUntil(lambda: not editor.busy)

    def apply(
        plan: TagPlan, cancel: CancellationToken, progress: Progress
    ) -> TagResult:
        while not cancel.cancelled:
            Event().wait(0.001)
        return TagResult(
            (FileResult(tagged_file, tagged_file, status),), status, error, warning
        )

    monkeypatch.setattr(window, "apply_changes", apply)
    editor.apply_plan()
    main.close()
    qtbot.waitUntil(lambda: not editor.busy)
    assert not main.closing
    qtbot.wait(100)
    assert editor.isVisible()
    assert (error or warning) in editor.status.text()
    main.close()
    qtbot.waitUntil(lambda: not main.isVisible())
