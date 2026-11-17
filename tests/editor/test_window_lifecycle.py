from pathlib import Path

from playback.test_playback import Output, Source, region
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QLineEdit
from pytestqt.qtbot import QtBot

from openaudiocopy.core.playback.model import Playlist
from openaudiocopy.preferences import Preferences
from openaudiocopy.ui.editor.window import EditorWindow
from openaudiocopy.ui.main_window import MainWindow

from .test_ui import sound_file as sound_file


def test_editor_does_not_block_main_window_or_share_its_playback(
    qtbot: QtBot, tmp_path: Path, sound_file: Path
) -> None:
    main = MainWindow(demo=True, settings=Preferences(tmp_path / "current.cfg"))
    qtbot.addWidget(main)
    main.show()
    main_playback = main.controller.playback.service
    drive_output = Output()
    drive_output.stalled = True
    main_playback._worker.factory = lambda: drive_output
    main_playback.play(Source(), Playlist((region(0, 100000),), ("Main playback",)))
    qtbot.waitUntil(lambda: drive_output.thread != 0)

    main.menus.actions["process_wav"].trigger()
    editor = main.document_windows[0]
    assert isinstance(editor, EditorWindow)
    assert editor.isWindow()
    assert editor.windowType() == Qt.WindowType.Window
    assert editor.windowModality() == Qt.WindowModality.NonModal
    assert QApplication.activeModalWidget() is None
    assert main.active_dialog is None
    assert editor.playback is not main_playback
    assert main_playback.busy and not drive_output.closed

    qtbot.keyClick(editor, Qt.Key.Key_Escape)
    assert main.document_windows == [editor] and editor.isVisible()

    title = main.metadata.fields["title"]
    assert isinstance(title, QLineEdit)
    qtbot.mouseClick(title, Qt.MouseButton.LeftButton)
    title.selectAll()
    qtbot.keyClicks(title, "Editing the main window")
    assert main.controller.disc.title == "Editing the main window"
    main.menus.actions["process_wav"].trigger()
    assert main.document_windows == [editor]

    editor_output = Output()
    editor_output.stalled = True
    editor.playback._worker.factory = lambda: editor_output
    editor.load(sound_file)
    qtbot.waitUntil(lambda: editor.document is not None and not editor.busy)
    editor.play()
    qtbot.waitUntil(lambda: editor_output.thread != 0)
    editor.playback.set_volume(0.25)
    assert main_playback.volume == 0.25
    assert main_playback.busy and not drive_output.closed

    playback = editor.playback
    editor.close()
    qtbot.waitUntil(lambda: not main.document_windows)
    assert playback._closed and editor_output.closed
    assert main.isVisible() and main_playback.busy and not drive_output.closed
    main.close()
    qtbot.waitUntil(lambda: not main.isVisible())
    assert drive_output.closed


def test_editor_follows_output_device_settings(qtbot: QtBot, tmp_path: Path) -> None:
    main = MainWindow(settings=Preferences(tmp_path / "current.cfg"))
    qtbot.addWidget(main)
    main.show()
    main.menus.actions["process_wav"].trigger()
    editor = main.document_windows[0]
    assert isinstance(editor, EditorWindow)

    main.controller.playback.service.set_device("chosen-output")
    assert editor.playback.device_id == "chosen-output"
    main.close()
    qtbot.waitUntil(lambda: not main.isVisible())
