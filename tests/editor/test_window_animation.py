"""Display refreshes paint current positions without periodic cursor timers."""

import pytest
from PySide6.QtCore import QEvent, QPoint
from PySide6.QtGui import QPaintEvent
from PySide6.QtWidgets import QApplication
from pytestqt.qtbot import QtBot
from support.editor import data

from openaudiocopy.ui.editor.canvas import AudioCanvas
from openaudiocopy.ui.widgets.window_animation import WindowAnimation


class RecordedCanvas(AudioCanvas):
    def __init__(self) -> None:
        super().__init__()
        self.paints: list[tuple[int | None, QPaintEvent]] = []

    def paintEvent(self, event: QPaintEvent) -> None:
        self.paints.append((self.playhead, QPaintEvent(event.region())))
        super().paintEvent(event)


def test_refresh_samples_position_and_paints_only_changed_columns(
    qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    canvas = RecordedCanvas()
    qtbot.addWidget(canvas)
    canvas.resize(1120, 600)
    canvas.set_data(data())
    canvas.show()
    qtbot.waitExposed(canvas)
    qtbot.wait(20)
    canvas.set_playhead(1000, immediate=True)

    current = [1000]
    animation = WindowAnimation(
        canvas, lambda: canvas.set_playhead(current[0], immediate=True)
    )
    window = canvas.windowHandle()
    assert window is not None
    requests = []
    monkeypatch.setattr(window, "requestUpdate", lambda: requests.append(True))
    animation.start()
    assert len(requests) == 1
    qtbot.wait(25)
    assert canvas.playhead == 1000

    canvas.paints.clear()
    axes = canvas._axes.cacheKey()
    plots = canvas._plots.cacheKey()
    current[0] = 12000
    QApplication.sendEvent(window, QEvent(QEvent.Type.UpdateRequest))
    assert len(canvas.paints) == 1
    position, event = canvas.paints[0]
    assert position == 12000
    assert not event.region().contains(
        QPoint(round(canvas._geometry.x(6000)), round(canvas.plot_rect().center().y()))
    )
    assert canvas._axes.cacheKey() == axes
    assert canvas._plots.cacheKey() == plots

    qtbot.wait(10)
    assert len(requests) == 2
    animation.stop()
    current[0] = 15000
    QApplication.sendEvent(window, QEvent(QEvent.Type.UpdateRequest))
    assert canvas.playhead == 12000
    assert not animation.eventFilter(window, QEvent(QEvent.Type.UpdateRequest))


def test_animation_waits_for_show_and_suspends_while_hidden(qtbot: QtBot) -> None:
    canvas = AudioCanvas()
    qtbot.addWidget(canvas)
    frames = []
    animation = WindowAnimation(canvas, lambda: frames.append(True))
    animation.start()
    qtbot.wait(30)
    assert not frames

    canvas.show()
    qtbot.waitUntil(lambda: len(frames) >= 3)
    canvas.hide()
    qtbot.wait(20)
    count = len(frames)
    qtbot.wait(40)
    assert len(frames) == count

    canvas.show()
    qtbot.waitUntil(lambda: len(frames) > count)
    animation.stop()
    count = len(frames)
    qtbot.wait(40)
    assert len(frames) == count
