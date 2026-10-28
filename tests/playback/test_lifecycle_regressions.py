"""Queued input and staggered worker completion must not undo lifecycle changes."""

from pathlib import Path
from threading import Event

from PySide6.QtWidgets import QAbstractSlider
from pytestqt.qtbot import QtBot

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.playback.model import Playlist
from openaudiocopy.ui.task_runner import TaskDialog

from .test_playback import Source, region
from .test_ui import close, window_for


def test_seek_input_cannot_restart_playback_during_drive_handoff(
    qtbot: QtBot, tmp_path: Path
) -> None:
    window, _outputs = window_for(qtbot, tmp_path)
    controller = window.controller.playback
    service = controller.service
    source = Source()
    source.block = True
    handed_off = []
    try:
        service.play(source, Playlist((region(0, 100000),), ("Blocked read",)))
        qtbot.waitUntil(lambda: source.active == 1)
        # Queue a keyboard seek just before an operation reserves the drive.
        window.position.setSliderPosition(10)
        controller._slider_action(
            QAbstractSlider.SliderAction.SliderSingleStepAdd.value
        )
        assert controller.handoff(lambda: handed_off.append(not service.busy))
        assert not window.position.isEnabled()
        # Mouse release can arrive even after the widget has been disabled.
        window.position.sliderReleased.emit()
        qtbot.wait(30)
        source.released.set()
        qtbot.waitUntil(lambda: bool(handed_off), timeout=2000)
        assert handed_off == [True]
        assert source.opens == 1
        assert not service.busy
    finally:
        source.released.set()
        close(qtbot, window)


def test_shutdown_continues_after_playback_then_task_dialog_settle(
    qtbot: QtBot, tmp_path: Path
) -> None:
    window, _outputs = window_for(qtbot, tmp_path)
    source = Source()
    source.block = True
    task_entered, task_release = Event(), Event()
    dialog = TaskDialog(window)

    def task(cancel: CancellationToken) -> None:
        task_entered.set()
        task_release.wait(5)
        cancel.check()

    try:
        window.controller.playback.service.play(
            source, Playlist((region(0, 100000),), ("Blocked read",))
        )
        qtbot.waitUntil(lambda: source.active == 1)
        window.show_dialog(dialog)
        dialog.runner.start(task)
        qtbot.waitUntil(task_entered.is_set)
        window.close()
        assert window.closing and window.isVisible()
        source.released.set()
        qtbot.waitUntil(lambda: dialog._closing)
        task_release.set()
        qtbot.waitUntil(lambda: not window.isVisible(), timeout=2000)
        assert not window.controller.playback.service.busy
    finally:
        source.released.set()
        task_release.set()
        close(qtbot, window)


def test_late_seek_and_output_change_do_not_revive_an_explicit_stop(
    qtbot: QtBot,
) -> None:
    from .test_playback import player

    source = Source()
    source.block = True
    with player(qtbot) as (service, _outputs):
        try:
            service.play(source, Playlist((region(0, 100000),), ("Blocked read",)))
            qtbot.waitUntil(lambda: source.active == 1)
            service.stop()
            service.seek(1000)
            service.set_device("another-output")
            source.released.set()
            qtbot.waitUntil(lambda: not service.busy, timeout=2000)
            service.seek(2000)
            assert not service.busy and source.opens == 1
        finally:
            source.released.set()


def test_new_handoff_replaces_a_queued_continuation_after_source_closes(
    qtbot: QtBot, tmp_path: Path
) -> None:
    window, _outputs = window_for(qtbot, tmp_path)
    controller = window.controller.playback
    service = controller.service
    source = Source()
    source.block = True
    actions = []

    def replace_action() -> None:
        service.idle.disconnect(replace_action)

        def action() -> None:
            actions.append("second")

        if not controller.handoff(action):
            action()

    try:
        service.play(source, Playlist((region(0, 100000),), ("Blocked read",)))
        qtbot.waitUntil(lambda: source.active == 1)
        assert controller.handoff(lambda: actions.append("first"))
        service.idle.connect(replace_action)
        source.released.set()
        qtbot.waitUntil(lambda: bool(actions))
        qtbot.wait(30)
        assert actions == ["second"]
    finally:
        source.released.set()
        close(qtbot, window)
