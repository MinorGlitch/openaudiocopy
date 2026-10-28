"""Normal menu flow, comparison worker, and shared audition/shutdown lifecycle."""

from pathlib import Path
from threading import Event

import pytest
from playback.test_playback import player
from playback.test_ui import close, window_for
from pytestqt.qtbot import QtBot
from splitting.test_split import write_audio

from openaudiocopy.core.comparison.model import CompareOptions
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.ui.workflows import compare_audio
from openaudiocopy.ui.workflows.compare_audio import CompareAudioDialog

from .helpers import pcm


def inputs(tmp_path: Path) -> tuple[Path, Path, bytes, bytes]:
    a, b = tmp_path / "a.wav", tmp_path / "b.flac"
    first = pcm(2000)
    second = bytearray(first)
    second[4000:4004] = b"bad!"
    second = pcm(47, seed=9) + bytes(second)
    write_audio(a, first)
    write_audio(b, second)
    return a, b, first, second


def wait_result(qtbot: QtBot, dialog: CompareAudioDialog) -> None:
    qtbot.waitUntil(lambda: dialog.comparison is not None, timeout=10000)
    assert not dialog.busy


def test_auto_compare_and_audition_corresponding_regions(
    qtbot: QtBot, tmp_path: Path
) -> None:
    a, b, first, second = inputs(tmp_path)
    with player(qtbot) as (service, outputs):
        dialog = CompareAudioDialog(a, b, service)
        qtbot.addWidget(dialog)
        dialog.show()
        wait_result(qtbot, dialog)
        assert "+47" in dialog.status.text()
        assert "complete files are not identical" in dialog.status.text()
        assert dialog.positions.topLevelItemCount() == 2
        assert not dialog.play_first.isEnabled()  # Unmatched prefix belongs to B.
        assert dialog.play_second.isEnabled()
        paired = dialog.positions.topLevelItem(1)
        assert paired is not None
        dialog.positions.setCurrentItem(paired)
        dialog.play_first.click()
        qtbot.waitUntil(lambda: bool(outputs) and not service.busy)
        assert bytes(outputs[0].pcm) == first
        dialog.play_second.click()
        qtbot.waitUntil(lambda: len(outputs) == 2 and not service.busy)
        assert bytes(outputs[1].pcm) == second[47 * 4 :]
        dialog.detect.setChecked(False)
        dialog.run_button.click()
        wait_result(qtbot, dialog)
        assert dialog.comparison is not None
        assert dialog.comparison.aligned is None
        assert "Sample offset:" not in dialog.status.text()
        dialog.close()


def test_changed_file_cannot_be_auditioned(qtbot: QtBot, tmp_path: Path) -> None:
    a, b, _, _ = inputs(tmp_path)
    with player(qtbot) as (service, outputs):
        dialog = CompareAudioDialog(a, b, service)
        qtbot.addWidget(dialog)
        dialog.show()
        wait_result(qtbot, dialog)
        b.write_bytes(b.read_bytes() + b"changed")
        dialog.play_second.click()
        assert "changed" in dialog.status.text()
        assert not outputs and not service.busy
        dialog.close()


@pytest.mark.parametrize("operation", ["cancel", "close", "shutdown"])
def test_cancel_close_and_shutdown_wait_for_worker_cleanup(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, operation: str
) -> None:
    entered, exited = Event(), Event()

    def wait(
        first: Path,
        second: Path,
        options: CompareOptions,
        cancel: CancellationToken,
        progress: object,
    ) -> None:
        entered.set()
        try:
            while True:
                cancel.wait(0.01)
        finally:
            exited.set()

    monkeypatch.setattr(compare_audio, "compare_files", wait)
    window, _ = window_for(qtbot, tmp_path)
    try:
        a, b, _, _ = inputs(tmp_path)
        dialog = CompareAudioDialog(a, b, window.controller.playback.service, window)
        window.show_dialog(dialog)
        qtbot.waitUntil(entered.is_set)
        if operation == "cancel":
            dialog.cancel_button.click()
            qtbot.waitUntil(lambda: not dialog.busy)
            assert dialog.comparison is None
            assert "cancelled" in dialog.status.text()
            assert dialog.isVisible()
        elif operation == "close":
            dialog.close()
            qtbot.waitUntil(lambda: window.active_dialog is None)
        else:
            window.close()
            qtbot.waitUntil(lambda: not window.isVisible(), timeout=10000)
        assert exited.is_set()
    finally:
        close(qtbot, window)


def test_pending_auto_start_cannot_run_after_close(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    called = []
    monkeypatch.setattr(
        compare_audio, "compare_files", lambda *args: called.append(args)
    )
    with player(qtbot) as (service, _):
        dialog = CompareAudioDialog(tmp_path / "a", tmp_path / "b", service)
        qtbot.addWidget(dialog)
        dialog.show()
        dialog.reject()
        qtbot.wait(10)
        assert not dialog.busy and not called


def test_menu_with_no_disc_and_cancelled_picker(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    a, b, _, _ = inputs(tmp_path)
    picks = iter((str(a), "", str(a), str(b)))
    monkeypatch.setattr(
        compare_audio.QFileDialog, "getOpenFileName", lambda *args: (next(picks), "")
    )
    window, _ = window_for(qtbot, tmp_path)
    try:
        window.controller.clear_disc()
        action = window.menus.actions["compare_wavs"]
        assert action.isEnabled() and not action.property("unimplemented")
        action.trigger()
        assert window.active_dialog is None
        action.trigger()
        dialog = window.active_dialog
        assert isinstance(dialog, CompareAudioDialog)
        wait_result(qtbot, dialog)
        dialog.close()
    finally:
        close(qtbot, window)


def test_close_during_audition_releases_playback(qtbot: QtBot, tmp_path: Path) -> None:
    a, b, _, _ = inputs(tmp_path)
    with player(qtbot) as (service, outputs):
        dialog = CompareAudioDialog(a, b, service)
        qtbot.addWidget(dialog)
        dialog.show()
        wait_result(qtbot, dialog)
        dialog.play_second.click()
        qtbot.waitUntil(lambda: bool(outputs))
        outputs[0].stalled = True
        dialog.close()
        qtbot.waitUntil(lambda: not service.busy and not dialog.isVisible())
        assert outputs[0].closed
