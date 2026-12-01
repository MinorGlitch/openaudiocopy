"""A zoomed playhead has one animation cadence, while paused seeks stay immediate."""

import wave
from pathlib import Path

import pytest
from pytestqt.qtbot import QtBot
from support.playback import Output, region
from support.windows import record_finished

from openaudiocopy.core.playback.model import PlaybackState, Playlist
from openaudiocopy.playback.service import PlaybackService
from openaudiocopy.ui.editor.inspection import ComparisonInspector
from openaudiocopy.ui.editor.window import EditorWindow


@pytest.mark.parametrize("comparison", (False, True))
def test_position_notifications_do_not_interrupt_playhead_animation(
    qtbot: QtBot,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    comparison: bool,
) -> None:
    path = tmp_path / "audio.wav"
    with wave.open(str(path), "wb") as output:
        output.setparams((2, 2, 44100, 0, "NONE", "not compressed"))
        output.writeframes(b"\x10\x01\x01\x10" * 22050)
    service = PlaybackService(output_factory=Output)
    if comparison:
        dialog = ComparisonInspector(path, path, service)
    else:
        dialog = EditorWindow(path, service, follow_playback=False)
    dialog_finished = record_finished(dialog)
    qtbot.addWidget(dialog)
    dialog.show()

    def loaded() -> bool:
        if isinstance(dialog, ComparisonInspector):
            return dialog.documents is not None and not dialog.busy
        return dialog.document is not None and not dialog.busy

    qtbot.waitUntil(loaded)
    if isinstance(dialog, ComparisonInspector):
        assert dialog.documents is not None
        audio = dialog.documents[0].snapshot
        view = dialog.views[0]
    else:
        assert dialog.document is not None
        audio = dialog.document.snapshot
        view = dialog.view
    view.set_range(1000, 5410)  # A tenth of a second, where clock jumps are visible.
    qtbot.waitUntil(lambda: not dialog.busy)
    if isinstance(dialog, EditorWindow):
        dialog._playing = audio
    position = [2000]
    monkeypatch.setattr(service, "current_position", lambda: position[0])
    service.source = audio
    service.playlist = Playlist((region(0, audio.frames),), ("Audio",))
    try:
        service.state = PlaybackState.PLAYING
        service.changed.emit()
        assert dialog._playhead_animation.running
        assert view.canvas.playhead == 2000

        position[0] = 2300
        service.position_changed.emit()
        assert view.canvas.playhead == 2000
        qtbot.waitUntil(lambda: view.canvas.playhead == 2300)

        if isinstance(dialog, EditorWindow):
            dialog.set_follow_playback(True)
            position[0] = 5600
            dialog.paint_playhead()
            assert (view.canvas.first, view.canvas.end) == (5410, 9820)
            assert view.canvas.playhead == 5600

            # A late refresh can cross several pages. The next page still starts
            # on the existing timeline, not at the delayed refresh's position.
            position[0] = 14500
            dialog.paint_playhead()
            assert (view.canvas.first, view.canvas.end) == (14230, 18640)

            position[0] = 2300
            dialog.paint_playhead()
            assert (view.canvas.first, view.canvas.end) == (1000, 5410)

        service.state = PlaybackState.PAUSED
        service.changed.emit()
        assert not dialog._playhead_animation.running
        position[0] = 4000
        service.position_changed.emit()
        assert view.canvas.playhead == 4000
    finally:
        dialog.reject()
        qtbot.waitUntil(lambda: bool(dialog_finished))
        qtbot.waitUntil(service.shutdown)
