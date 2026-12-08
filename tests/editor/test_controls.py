"""Editor transport, channel display and navigation stay independent of edits."""

import struct
import wave
from pathlib import Path

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QMessageBox
from pytestqt.qtbot import QtBot
from support.editor import editor as editor_fixture
from support.editor import sound_file as sound_file
from support.playback import Output
from support.windows import record_finished

from openaudiocopy.application.editor.files import open_document, save_audio
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.playback.model import PlaybackState
from openaudiocopy.playback.service import PlaybackService
from openaudiocopy.ui.editor.window import EditorWindow
from openaudiocopy.ui.widgets.level_meter import LevelMeter
from openaudiocopy.ui.widgets.volume import VolumeControl

editor = editor_fixture


def test_volume_db_mute_restore_and_shared_changes(qtbot: QtBot) -> None:
    control = VolumeControl()
    qtbot.addWidget(control)
    values: list[float] = []
    control.changed.connect(values.append)
    control.slider.setValue(-120)
    assert values[-1] == pytest.approx(10 ** (-12 / 20))
    assert control.readout.text() == "-12.0 dB"
    control.mute.click()
    assert values[-1] == 0
    assert control.mute.isChecked()
    control.mute.click()
    assert values[-1] == pytest.approx(10 ** (-12 / 20))
    control.slider.setValue(0)
    assert values[-1] == 1.0
    control.set_volume(0.25)
    assert control.slider.value() == -120
    assert values[-1] == 1.0  # Updating a view must not change the shared setting.


def test_channel_view_is_independent_of_edit_target_and_export(
    editor: EditorWindow, monkeypatch: pytest.MonkeyPatch
) -> None:
    editor.channels.setCurrentIndex(2)  # Edit right only.
    data = editor.view.canvas.data
    assert data is not None

    def unexpected_request() -> None:
        raise AssertionError("Channel visibility must reuse the prepared plot")

    monkeypatch.setattr(editor.view, "request", unexpected_request)
    editor.view.channels.setCurrentIndex(1)  # Display left only.
    assert editor.view.canvas.data is data
    assert editor.channels.currentIndex() == 2
    assert {channel for _, channel, _ in editor.view.canvas._geometry.panes} == {0}
    assert editor.view.canvas.export_snapshot().channels == 1
    editor.view.channels.setCurrentIndex(2)
    assert {channel for _, channel, _ in editor.view.canvas._geometry.panes} == {1}
    editor.view.channels.setCurrentIndex(0)
    assert {channel for _, channel, _ in editor.view.canvas._geometry.panes} == {0, 1}


def test_zoom_slider_fit_and_selection_preserve_audio(
    editor: EditorWindow, qtbot: QtBot
) -> None:
    assert editor.document is not None
    source = editor.document.snapshot
    editor.view.zoom_slider.setValue(500)
    qtbot.waitUntil(lambda: editor.view.canvas.end - editor.view.canvas.first < 200)
    editor.select(2000, 5000)
    editor.view.zoom_selection.click()
    assert (editor.view.canvas.first, editor.view.canvas.end) == (2000, 5000)
    editor.view.fit.click()
    assert (editor.view.canvas.first, editor.view.canvas.end) == (0, source.frames)
    assert editor.view.zoom_slider.value() == 0
    assert editor.document.snapshot is source


def test_peak_hold_decay_and_clip_reset(qtbot: QtBot) -> None:
    meter = LevelMeter()
    qtbot.addWidget(meter)
    meter._updated = 0
    meter.advance((1.0, 0.5), now=0)
    assert meter.levels == pytest.approx([0, -6.0206])
    assert meter.clipped == [True, False]
    meter.advance((0.0, 0.0), now=0.5)
    assert meter.levels == pytest.approx([-12, -18.0206])
    assert meter.peaks[0] == 0
    qtbot.mouseClick(meter, Qt.MouseButton.LeftButton)
    assert meter.clipped == [False, False]
    meter.advance((0.0, 0.0), now=5)
    assert meter.settled


@pytest.mark.parametrize("width", (1120, 1708))
def test_footer_messages_and_actions_do_not_move_the_canvas(
    editor: EditorWindow, width: int
) -> None:
    # The window is never narrower than its controls with all of them shown,
    # which some fonts, such as Windows' own, make wider than 1120 pixels.
    optional = (
        editor.progress,
        editor.cancel_button,
        editor.pop_choices,
        editor.original_button,
        editor.apply_button,
        editor.discard_button,
        editor.context_controls,
    )
    shown = [widget.isVisible() for widget in optional]
    for widget in optional:
        widget.setVisible(True)
    QApplication.processEvents()
    width = max(width, editor.minimumSizeHint().width())
    for widget, visible in zip(optional, shown, strict=True):
        widget.setVisible(visible)

    editor.resize(width, 820)
    QApplication.processEvents()
    canvas_rect = editor.view.geometry()
    footer_rect = editor.transport.geometry()

    messages = ("Saved", "Could not save the file.\n" + "/long/path/" * 100, "")
    for message in messages:
        editor.status.setText(message)
        editor.progress.setVisible(bool(message))
        editor.cancel_button.setVisible(bool(message))
        QApplication.processEvents()
        assert editor.view.geometry() == canvas_rect
        assert editor.transport.geometry() == footer_rect
        assert editor.status.text() == message
        assert editor.status.toolTip() == message

    for visible in (True, False):
        editor.status.setText("Preview ready" if visible else "")
        for widget in (
            editor.pop_choices,
            editor.original_button,
            editor.apply_button,
            editor.discard_button,
            editor.context_controls,
        ):
            widget.setVisible(visible)
        QApplication.processEvents()
        assert editor.view.geometry() == canvas_rect
        assert editor.transport.geometry() == footer_rect


def test_status_details_preserve_multiline_errors(
    editor: EditorWindow, monkeypatch: pytest.MonkeyPatch
) -> None:
    message = "Could not save the file.\n" + "/long/path/" * 100
    editor.status.setText(message)
    displayed: list[str] = []

    def show_details(box: QMessageBox) -> int:
        assert box.textFormat() == Qt.TextFormat.PlainText
        displayed.append(box.text())
        return 0

    monkeypatch.setattr(QMessageBox, "exec", show_details)
    editor.status_bar.details.click()
    assert displayed == [message]


@pytest.mark.parametrize("gain", (1.0, 0.25))
@pytest.mark.parametrize("suffix", (".wav", ".flac"))
def test_editor_playback_keeps_quiet_and_loud_pcm_exact(
    qtbot: QtBot, tmp_path: Path, gain: float, suffix: str
) -> None:
    # Different levels and channel polarity catch normalization, compression,
    # truncation and channel mixing before the native output's volume control.
    pcm = b"".join(
        struct.pack("<hh", level, -level) * 4410 for level in (100, 10000, 300, 30000)
    )
    path = tmp_path / "dynamics.wav"
    with wave.open(str(path), "wb") as stream:
        stream.setparams((2, 2, 44100, 0, "NONE", "not compressed"))
        stream.writeframes(pcm)
    if suffix == ".flac":
        token = CancellationToken()
        document = open_document(path, token, working_directory=tmp_path)
        path = path.with_suffix(".flac")
        save_audio(document.snapshot, document.metadata.tags, path, None, token)
    output = Output()
    service = PlaybackService(output_factory=lambda: output)
    service.set_volume(gain)
    dialog = EditorWindow(path, service)
    dialog_finished = record_finished(dialog)
    qtbot.addWidget(dialog)
    dialog.show()
    try:
        qtbot.waitUntil(lambda: dialog.document is not None and not dialog.busy)
        assert dialog.transport.volume.slider.orientation() == Qt.Orientation.Vertical
        assert dialog.transport.meter.height() > dialog.transport.meter.width()
        dialog.transport.play_button.click()
        qtbot.waitUntil(lambda: output.closed)
        qtbot.waitUntil(lambda: service.state == PlaybackState.STOPPED)
        assert output.pcm == pcm
        assert output.level == gain
        assert dialog.transport.volume.slider.value() == (0 if gain == 1 else -120)
    finally:
        dialog.reject()
        qtbot.waitUntil(lambda: bool(dialog_finished))
        qtbot.waitUntil(service.shutdown)


def test_toggle_cannot_interrupt_a_pending_stop(editor: EditorWindow) -> None:
    assert editor.document is not None
    service = editor.playback
    editor._playing = editor.document.snapshot
    service.source = editor._playing
    service.state = PlaybackState.STOPPING
    service._target = PlaybackState.STOPPED
    editor.refresh()
    assert not editor.transport.play_button.isEnabled()
    editor.toggle_playback()
    assert service._target == PlaybackState.STOPPED
    service.stop()
