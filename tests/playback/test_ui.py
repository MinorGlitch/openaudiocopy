"""The normal transport, virtual drive and drive handoff share one service."""

from pathlib import Path

import pytest
from PySide6.QtCore import QItemSelectionModel
from pytestqt.qtbot import QtBot

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.operation import ExtractionOperation
from openaudiocopy.core.playback.model import PlaybackState
from openaudiocopy.preferences import Preferences
from openaudiocopy.ui.main_window import MainWindow
from openaudiocopy.ui.workflows.copy_range import CopyRangeDialog

from .test_playback import Output


def window_for(qtbot: QtBot, tmp_path: Path) -> tuple[MainWindow, list[Output]]:
    window = MainWindow(settings=Preferences(tmp_path / "current.cfg"))
    qtbot.addWidget(window)
    window.controller.load_virtual("quick")
    outputs = []

    def factory() -> Output:
        output = Output()
        outputs.append(output)
        return output

    window.controller.playback.service._worker.factory = factory
    window.show()
    return window, outputs


def close(qtbot: QtBot, window: MainWindow) -> None:
    window.close()
    qtbot.waitUntil(lambda: not window.isVisible(), timeout=10000)
    assert not window.controller.playback.service.busy


def test_highlight_selection_ignores_checkboxes_and_pause_releases_drive(
    qtbot: QtBot, tmp_path: Path
) -> None:
    window, outputs = window_for(qtbot, tmp_path)
    controller = window.controller
    try:
        window.model.check_all(False)
        selection = window.table.selectionModel()
        selection.select(
            window.model.index(1, 0),
            QItemSelectionModel.SelectionFlag.ClearAndSelect
            | QItemSelectionModel.SelectionFlag.Rows,
        )
        controller.transport("play")
        qtbot.waitUntil(lambda: bool(outputs) and bool(outputs[0].pcm))
        service = controller.playback.service
        assert service.playlist is not None
        assert service.playlist.labels == ("Track 02",)
        controller.transport("pause")
        qtbot.waitUntil(lambda: service.state == PlaybackState.PAUSED)
        drive = controller.audio_drive
        assert drive is not None
        with drive.open(drive.layout.media_id, cancel=CancellationToken()):
            pass
        controller.transport("pause")
        qtbot.waitUntil(lambda: len(outputs) == 2 and bool(outputs[1].pcm))
    finally:
        close(qtbot, window)


def test_range_preview_and_close_stop_source(qtbot: QtBot, tmp_path: Path) -> None:
    window, outputs = window_for(qtbot, tmp_path)
    try:
        window.controller.execute("range_wav")
        qtbot.waitUntil(lambda: isinstance(window.active_dialog, CopyRangeDialog))
        dialog = window.active_dialog
        assert isinstance(dialog, CopyRangeDialog)
        first = window.controller.disc.tracks[0].start_frames
        dialog.start_position.set_position(first + 75)
        dialog.end_position.set_position(first + 150)
        dialog.play_button.click()
        qtbot.waitUntil(lambda: bool(outputs) and bool(outputs[0].pcm))
        service = window.controller.playback.service
        assert service.playlist is not None
        assert service.playlist.ranges[0].start == (first + 75) * 588
        dialog.reject()
        qtbot.waitUntil(lambda: not service.busy)
        assert outputs[0].closed
    finally:
        close(qtbot, window)


def test_test_pass_waits_for_playback_then_reads_virtual_drive(
    qtbot: QtBot, tmp_path: Path
) -> None:
    window, outputs = window_for(qtbot, tmp_path)
    controller = window.controller
    try:
        controller.settings.update(
            {"drive/extraction/mode": "burst", "general/show_status": False}
        )
        window.model.check_all(False)
        window.model.tracks[0].checked = True
        controller.transport("play")
        qtbot.waitUntil(lambda: bool(outputs) and bool(outputs[0].pcm))
        (tmp_path / "test").mkdir()
        dialog = controller.start_extraction(
            tmp_path / "test", operation=ExtractionOperation.TEST
        )
        qtbot.waitUntil(lambda: dialog.job_result is not None, timeout=15000)
        assert outputs[0].closed
        assert dialog.job_result is not None and dialog.job_result.failure is None
        assert not controller.playback.service.busy
        dialog.accept()
    finally:
        close(qtbot, window)


def test_replacing_paused_disc_cannot_resume_the_old_source(
    qtbot: QtBot, tmp_path: Path
) -> None:
    window, outputs = window_for(qtbot, tmp_path)
    controller = window.controller
    try:
        controller.transport("play")
        qtbot.waitUntil(lambda: bool(outputs) and bool(outputs[0].pcm))
        controller.transport("pause")
        service = controller.playback.service
        qtbot.waitUntil(lambda: service.state == PlaybackState.PAUSED)
        controller.clear_disc()
        assert service.state == PlaybackState.STOPPED
        assert controller.audio_drive is None
        assert not window.drive.buttons["play"].isEnabled()
    finally:
        close(qtbot, window)


def test_keyboard_seek_uses_playlist_time_while_paused(
    qtbot: QtBot, tmp_path: Path
) -> None:
    from PySide6.QtCore import Qt

    window, outputs = window_for(qtbot, tmp_path)
    controller = window.controller
    try:
        controller.transport("play")
        qtbot.waitUntil(lambda: bool(outputs) and bool(outputs[0].pcm))
        controller.transport("pause")
        service = controller.playback.service
        qtbot.waitUntil(lambda: service.state == PlaybackState.PAUSED)
        start = window.position.value()
        qtbot.keyClick(window.position, Qt.Key.Key_Right)
        qtbot.waitUntil(lambda: service.position == (start + 25) * 588)
        assert service.state == PlaybackState.PAUSED
    finally:
        close(qtbot, window)


def test_encoding_wait_does_not_reserve_the_drive(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from threading import Event

    from openaudiocopy.encoding.batch import EncodingBatch
    from openaudiocopy.encoding.model import EncodingSnapshot

    release = Event()
    entered = Event()
    original = EncodingBatch.finish

    def wait_for_encoder(
        batch: EncodingBatch, cancel: CancellationToken
    ) -> tuple[tuple[EncodingSnapshot, ...], tuple[Path, ...]]:
        entered.set()
        while not release.is_set():
            cancel.wait(0.01)
        return original(batch, cancel)

    monkeypatch.setattr(EncodingBatch, "finish", wait_for_encoder)
    window, outputs = window_for(qtbot, tmp_path)
    controller = window.controller
    try:
        controller.settings.update(
            {"drive/extraction/mode": "burst", "general/show_status": False}
        )
        window.model.check_all(False)
        window.model.tracks[0].checked = True
        dialog = controller.start_extraction(tmp_path, compressed=True)
        qtbot.waitUntil(
            lambda: entered.is_set() and not controller.engine.reading, timeout=10000
        )
        assert controller.engine.busy
        controller.transport("play")
        qtbot.waitUntil(lambda: bool(outputs) and bool(outputs[0].pcm))
        controller.transport("stop")
        release.set()
        qtbot.waitUntil(lambda: dialog.job_result is not None, timeout=10000)
        assert dialog.job_result is not None and dialog.job_result.failure is None
        dialog.accept()
    finally:
        release.set()
        close(qtbot, window)


def test_editor_and_options_share_volume_and_persist_it_on_close(
    qtbot: QtBot, tmp_path: Path
) -> None:
    from openaudiocopy.ui.editor.window import EditorWindow
    from openaudiocopy.ui.workflows.playback_options import PlaybackOptionsDialog

    path = tmp_path / "volume.cfg"
    settings = Preferences(path)
    settings.update({"playback/volume": 50})
    window = MainWindow(settings=settings)
    qtbot.addWidget(window)
    window.show()
    service = window.controller.playback.service
    dialog = EditorWindow(None, service)
    options = PlaybackOptionsDialog(service, settings, window)
    qtbot.addWidget(dialog)
    qtbot.addWidget(options)
    try:
        assert service.volume == 0.25  # Preserve the user's saved choice.
        assert dialog.transport.volume.slider.value() == -120
        dialog.transport.volume.slider.setValue(-60)
        assert options.volume.slider.value() == -60
        qtbot.waitUntil(lambda: settings.get("playback/volume") == 71)
        options.volume.slider.setValue(0)
        assert dialog.transport.volume.slider.value() == 0
        assert service.volume == 1.0
    finally:
        options.reject()
        dialog.reject()
        qtbot.waitUntil(lambda: dialog._dismissed)
        close(qtbot, window)
    assert Preferences(path).get("playback/volume") == 100
