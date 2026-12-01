"""Standalone CUE acquisition cannot continue after cancellation or shutdown."""

from dataclasses import replace
from pathlib import Path
from threading import Event

import pytest
from PySide6.QtWidgets import QDialog, QDialogButtonBox
from pytestqt.qtbot import QtBot
from support.outputs import image_drive

from openaudiocopy.application.disc_codes import CodePreparation
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import AudioDrive
from openaudiocopy.core.models.encoding import AudioTags
from openaudiocopy.core.models.output import CueMetadataSettings
from openaudiocopy.core.planning.plan import ExtractionPlan, make_plan
from openaudiocopy.ui.workflows import cue_export


def dialog(qtbot: QtBot, tmp_path: Path) -> cue_export.CuePreparationDialog:
    drive = image_drive()
    plan = make_plan(
        drive.info,
        drive.layout,
        [1, 2],
        {},
        tmp_path,
        create_cue=True,
        cue_metadata=CueMetadataSettings(read_codes=True),
    )
    result = cue_export.CuePreparationDialog(plan, drive)
    qtbot.addWidget(result)
    result.show()
    return result


@pytest.mark.parametrize("warnings", [(), ("Track 02 ISRC: Not supported.",)])
def test_prepared_plan_continues_automatically_or_after_warning_review(
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    warnings: tuple[str, ...],
) -> None:
    progress = dialog(qtbot, tmp_path)
    final_plan = replace(
        progress.plan,
        tags=AudioTags(values=(("BARCODE", "1234567890123"),)),
    )
    preparation = CodePreparation(final_plan, warnings)
    calls = []

    def prepare(
        plan: ExtractionPlan, drive: AudioDrive, cancel: CancellationToken
    ) -> CodePreparation:
        calls.append((plan, drive))
        cancel.check()
        return preparation

    monkeypatch.setattr(cue_export, "prepare_disc_codes", prepare)
    progress.accept()
    assert progress.isVisible()
    progress.start()
    progress.start()
    qtbot.waitUntil(lambda: not progress.busy)
    assert calls == [(progress.plan, progress.drive)]
    assert progress.prepared_plan is final_plan
    assert progress.preparation is preparation

    if warnings:
        assert progress.isVisible()
        assert progress.status.text() == warnings[0]
        assert progress.continue_button.isVisible()
        progress.continue_button.click()
    assert progress.result() == QDialog.DialogCode.Accepted
    assert not progress.isVisible()


def test_read_error_requires_close_without_prepared_output(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    progress = dialog(qtbot, tmp_path)

    def fail(*_args: object) -> None:
        raise ValueError("The disc changed")

    monkeypatch.setattr(cue_export, "prepare_disc_codes", fail)
    progress.start()
    qtbot.waitUntil(lambda: not progress.busy)
    assert progress.isVisible()
    assert "The disc changed" in progress.status.text()
    assert progress.prepared_plan is None
    assert not progress.continue_button.isVisible()
    close = progress.buttons.button(QDialogButtonBox.StandardButton.Cancel)
    assert close.text() == "Close"
    close.click()
    assert progress.result() == QDialog.DialogCode.Rejected


@pytest.mark.parametrize("close_window", [False, True])
def test_cancel_discards_even_a_late_successful_result(
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    close_window: bool,
) -> None:
    progress = dialog(qtbot, tmp_path)
    entered, release = Event(), Event()
    accepted = []
    progress.accepted.connect(lambda: accepted.append(True))

    def prepare(
        plan: ExtractionPlan, drive: AudioDrive, cancel: CancellationToken
    ) -> CodePreparation:
        entered.set()
        assert release.wait(5)
        return CodePreparation(plan)

    monkeypatch.setattr(cue_export, "prepare_disc_codes", prepare)
    progress.start()
    try:
        qtbot.waitUntil(entered.is_set)
        if close_window:
            progress.close()
        else:
            progress.reject()
        assert progress.busy and progress._closing
        assert not progress.buttons.isEnabled()
    finally:
        release.set()
        qtbot.waitUntil(lambda: not progress.busy)

    assert accepted == []
    assert progress.prepared_plan is None and progress.preparation is None
    assert progress.result() == QDialog.DialogCode.Rejected
    assert not progress.isVisible()


def test_dismissed_dialog_does_not_start_queued_work(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    progress = dialog(qtbot, tmp_path)
    calls = []
    monkeypatch.setattr(
        cue_export, "prepare_disc_codes", lambda *_args: calls.append(1)
    )
    progress.reject()
    progress.start()
    assert not progress.busy and not calls
