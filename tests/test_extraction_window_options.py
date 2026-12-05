"""EAC's extraction window choices: cancel, results, power and overwriting."""

import shutil
from pathlib import Path

import pytest
from PySide6.QtWidgets import QMessageBox
from pytestqt.qtbot import QtBot
from shiboken6 import isValid

from openaudiocopy.application.power import PowerAction, system_command
from openaudiocopy.core.jobs.model import JobPhase
from openaudiocopy.demo.power import VirtualPower
from openaudiocopy.preferences import Preferences
from openaudiocopy.ui.main_window import MainWindow
from openaudiocopy.ui.workflows import engine_extraction, existing_outputs
from openaudiocopy.ui.workflows.engine_extraction import (
    EngineExtractionDialog,
    EngineResultsDialog,
)
from openaudiocopy.ui.workflows.existing_outputs import ExtractionNotStarted
from openaudiocopy.ui.workflows.power_warning import PowerWarningDialog

Answer = QMessageBox.StandardButton


@pytest.fixture
def window(qtbot: QtBot, tmp_path: Path) -> MainWindow:
    settings = Preferences(tmp_path / "current.cfg")
    settings.update({"drive/offset/accuraterip": False})
    window = MainWindow(settings=settings, library_path=tmp_path / "library.sqlite3")
    qtbot.addWidget(window)
    window.controller.load_virtual("quick")
    insertion = window.controller.insertion
    insertion.dismiss()
    qtbot.waitUntil(lambda: not insertion.runner.busy)
    window.show()
    return window


def finish(qtbot: QtBot, dialog: EngineExtractionDialog) -> None:
    qtbot.waitUntil(lambda: dialog.job_result is not None, timeout=30000)


@pytest.mark.real_timing
def test_cancel_asks_first_and_no_keeps_extracting(
    qtbot: QtBot,
    window: MainWindow,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked: list[str] = []

    def question(_parent: object, title: str, text: str) -> Answer:
        asked.append(text)
        return Answer.No if len(asked) == 1 else Answer.Yes

    monkeypatch.setattr(engine_extraction, "cancel_confirmed", _real_cancel_confirmed)
    monkeypatch.setattr(QMessageBox, "question", question)

    dialog = window.controller.start_extraction(tmp_path)
    qtbot.waitUntil(lambda: dialog.running)
    dialog.reject()
    assert asked == ["Do you really want to cancel extraction?"]
    assert dialog.running and dialog.isVisible()

    dialog.reject()
    finish(qtbot, dialog)
    assert dialog.job_result is not None
    assert dialog.job_result.phase == JobPhase.CANCELLED


_real_cancel_confirmed = engine_extraction.cancel_confirmed


@pytest.mark.parametrize("show_status", [True, False])
def test_the_progress_window_closes_when_the_run_ends(
    qtbot: QtBot, window: MainWindow, tmp_path: Path, show_status: bool
) -> None:
    window.controller.settings.update({"general/show_status": show_status})
    dialog = window.controller.start_extraction(tmp_path)
    finish(qtbot, dialog)

    # As in EAC, the progress window closes, and the status report follows
    # when it is to be shown. Nothing is left waiting for an OK.
    assert not isValid(dialog) or not dialog.isVisible()
    if show_status:
        qtbot.waitUntil(lambda: isinstance(window.active_dialog, EngineResultsDialog))
        results = window.active_dialog
        assert isinstance(results, EngineResultsDialog)
        results.accept()
    qtbot.waitUntil(lambda: window.active_dialog is None)


@pytest.mark.parametrize("answer", ["countdown", "cancel"])
def test_power_action_after_extraction_is_simulated_in_the_virtual_workspace(
    qtbot: QtBot, window: MainWindow, tmp_path: Path, answer: str
) -> None:
    window.controller.settings.update(
        {"general/offer_power_action": True, "general/power_action": "restart"}
    )
    controller = window.controller
    assert isinstance(controller.power, VirtualPower)

    dialog = controller.start_extraction(tmp_path)
    assert dialog.power_box is not None and dialog.power_box.isVisible()
    assert dialog.power_box.text() == "Restart computer after extraction finished"
    dialog.power_box.setChecked(True)
    finish(qtbot, dialog)

    qtbot.waitUntil(lambda: isinstance(window.active_dialog, PowerWarningDialog))
    warning = window.active_dialog
    assert isinstance(warning, PowerWarningDialog)
    assert "restarted in 30 seconds" in warning.countdown.text()
    if answer == "cancel":
        warning.reject()
        assert controller.power.performed == []
    else:
        warning.accept()
        assert controller.power.performed == [PowerAction.RESTART]
        assert "Virtual workspace" in window.profiles.notice.text()


def test_power_action_is_not_offered_unless_chosen(
    qtbot: QtBot, window: MainWindow, tmp_path: Path
) -> None:
    dialog = window.controller.start_extraction(tmp_path)
    assert dialog.power_box is None
    finish(qtbot, dialog)


def test_system_power_commands() -> None:
    assert system_command(PowerAction.SHUTDOWN, "linux") == ["systemctl", "poweroff"]
    assert system_command(PowerAction.HIBERNATE, "win32") == ["shutdown", "/h"]
    assert system_command(PowerAction.RESTART, "darwin")[-1].endswith("restart")
    with pytest.raises(OSError):
        system_command(PowerAction.HIBERNATE, "darwin")


def first_file(window: MainWindow, destination: Path) -> Path:
    plan = window.controller._plan_output(destination)
    relative, tracks = plan.planned_outputs()[0]
    assert tracks == (plan.tracks[0].source.number,)
    return destination / relative


def test_existing_files_still_refuse_without_the_question(
    qtbot: QtBot, window: MainWindow, tmp_path: Path
) -> None:
    existing = first_file(window, tmp_path)
    existing.write_bytes(b"earlier")
    dialog = window.controller.start_extraction(tmp_path)
    finish(qtbot, dialog)
    assert dialog.job_result is not None
    assert dialog.job_result.phase == JobPhase.FAILED
    failure = dialog.job_result.failure
    assert failure is not None and existing.name in failure.message
    assert existing.read_bytes() == b"earlier"


@pytest.mark.parametrize("answer", [Answer.No, Answer.NoToAll])
def test_keeping_an_existing_file_leaves_its_track_out(
    qtbot: QtBot,
    window: MainWindow,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    answer: Answer,
) -> None:
    window.controller.settings.update({"general/ask_overwrite": True})
    existing = first_file(window, tmp_path)
    existing.write_bytes(b"earlier")
    asked: list[Path] = []

    def overwrite_answer(_parent: object, path: Path) -> Answer:
        asked.append(path)
        return answer

    monkeypatch.setattr(existing_outputs, "overwrite_answer", overwrite_answer)

    dialog = window.controller.start_extraction(tmp_path)
    assert asked == [existing]
    first = window.controller.disc.tracks[0].number
    assert first not in [track.source.number for track in dialog.plan.tracks]
    finish(qtbot, dialog)
    assert dialog.job_result is not None
    assert dialog.job_result.phase == JobPhase.COMPLETED
    assert existing.read_bytes() == b"earlier"


def test_overwriting_moves_the_earlier_file_to_the_trash(
    qtbot: QtBot,
    window: MainWindow,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    window.controller.settings.update({"general/ask_overwrite": True})
    rip = tmp_path / "rip"
    rip.mkdir()
    existing = first_file(window, rip)
    existing.write_bytes(b"earlier")
    trash = tmp_path / "trash"
    trash.mkdir()
    monkeypatch.setattr(
        existing_outputs,
        "move_to_trash",
        lambda path: shutil.move(path, trash / path.name),
    )
    monkeypatch.setattr(
        existing_outputs, "overwrite_answer", lambda _parent, _path: Answer.YesToAll
    )

    dialog = window.controller.start_extraction(rip)
    assert len(dialog.plan.tracks) == len(window.controller.disc.tracks)
    finish(qtbot, dialog)
    assert dialog.job_result is not None
    assert dialog.job_result.phase == JobPhase.COMPLETED
    assert (trash / existing.name).read_bytes() == b"earlier"
    assert existing.read_bytes()[:4] == b"RIFF"


def test_keeping_every_existing_file_starts_nothing(
    window: MainWindow, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    window.controller.settings.update({"general/ask_overwrite": True})
    window.model.check_all(False)
    window.model.check_rows([0], True)
    first_file(window, tmp_path).write_bytes(b"earlier")
    monkeypatch.setattr(
        existing_outputs, "overwrite_answer", lambda _parent, _path: Answer.No
    )
    with pytest.raises(ExtractionNotStarted):
        window.controller.start_extraction(tmp_path)
