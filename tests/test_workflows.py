"""Behavior checks for audio workflow presentation, without an audio backend."""

from pathlib import Path

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog, QDialogButtonBox, QGroupBox
from pytestqt.qtbot import QtBot

from openaudiocopy.ui.workflows import (
    AccurateRipResultsDialog,
    AccurateRipSubmissionDialog,
    AnalyzingDialog,
    CDInformation,
    CDInformationDialog,
    CompressionQueueDialog,
    CompressionTask,
    CopyRangeDialog,
    ExtractionDialog,
    ExtractionPhase,
    PossibleErrorsDialog,
    ResultsDialog,
    TrackOutcome,
    TrackResult,
)


def test_extraction_preview_completes_and_reports_only_preview_results(
    qtbot: QtBot,
) -> None:
    dialog = ExtractionDialog(["First", "Second"])
    qtbot.addWidget(dialog)
    dialog.show()

    assert dialog.phase == ExtractionPhase.QUEUED

    qtbot.mouseClick(dialog.start_button, Qt.MouseButton.LeftButton)
    dialog.timer.stop()

    for _ in range(40):
        dialog.advance()

    assert dialog.phase == ExtractionPhase.COMPLETED
    assert dialog.total_progress.bar.value() == 100
    assert [result.outcome for result in dialog.results] == [
        TrackOutcome.PREVIEW_COMPLETE
    ] * 2
    assert all(result.verification == "Not run" for result in dialog.results)
    assert not dialog.timer.isActive()

    qtbot.mouseClick(dialog.cancel_button, Qt.MouseButton.LeftButton)

    assert dialog.result() == QDialog.DialogCode.Accepted


def test_skipping_then_escape_cancels_only_remaining_tracks(qtbot: QtBot) -> None:
    dialog = ExtractionDialog(["First", "Second", "Third"])
    qtbot.addWidget(dialog)
    dialog.show()
    dialog.start()
    dialog.timer.stop()
    qtbot.mouseClick(dialog.skip_button, Qt.MouseButton.LeftButton)
    qtbot.keyClick(dialog, Qt.Key.Key_Escape)

    assert dialog.phase == ExtractionPhase.CANCELLED
    assert [result.outcome for result in dialog.results] == [
        TrackOutcome.SKIPPED,
        TrackOutcome.CANCELLED,
        TrackOutcome.WAITING,
    ]

    dialog.advance()
    dialog.start()

    assert len(dialog.results) == 3
    assert not dialog.timer.isActive()


def test_real_extraction_cannot_accidentally_run_the_demo(qtbot: QtBot) -> None:
    dialog = ExtractionDialog(["First"], demo=False)
    qtbot.addWidget(dialog)
    dialog.start()
    dialog.advance()

    assert dialog.phase == ExtractionPhase.QUEUED
    assert not dialog.timer.isActive()
    assert not dialog.start_button.isEnabled()
    assert dialog.results == ()


def test_empty_extraction_has_no_start_action(qtbot: QtBot) -> None:
    dialog = ExtractionDialog([])
    qtbot.addWidget(dialog)
    dialog.start()

    assert not dialog.start_button.isEnabled()
    assert dialog.phase == ExtractionPhase.QUEUED


def test_copy_range_keeps_position_controls_consistent_and_ends_50_sectors_apart(
    qtbot: QtBot,
) -> None:
    dialog = CopyRangeDialog(total_frames=9000, track_boundaries=(0, 4500))
    qtbot.addWidget(dialog)
    dialog.show()
    dialog.start_position.time.minutes.setValue(1)

    assert dialog.selected_range == (4500, 9000)
    assert dialog.start_position.block.value() == 4500
    assert dialog.start_position.track.text() == "2"

    # As in EAC, each end stops 50 sectors short of the other.
    dialog.end_position.block.setValue(4000)
    assert dialog.end_position.position == 4550
    assert dialog.end_position.block.value() == 4550
    dialog.start_position.slider.setValue(8999)
    assert dialog.start_position.position == 4500
    dialog.start_position.time.minutes.setValue(0)
    dialog.end_position.slider.setValue(30)
    assert dialog.selected_range == (0, 51)
    assert dialog.buttons.button(QDialogButtonBox.StandardButton.Ok).isEnabled()
    dialog.start_position.time.minutes.setValue(1)
    assert dialog.start_position.position == 0

    dialog.end_position.time.minutes.setValue(1)
    dialog.end_position.time.seconds.setValue(59)
    dialog.end_position.time.frames.setValue(74)
    dialog.start_position.time.minutes.setValue(1)

    assert dialog.selected_range == (4500, 9000)
    assert dialog.end_position.time.seconds.value() == 59

    qtbot.mouseClick(
        dialog.buttons.button(QDialogButtonBox.StandardButton.Ok),
        Qt.MouseButton.LeftButton,
    )

    assert dialog.result() == QDialog.DialogCode.Accepted


def test_copy_range_snap_and_frame_bounds(qtbot: QtBot) -> None:
    dialog = CopyRangeDialog(total_frames=9000, track_boundaries=(4500,))
    qtbot.addWidget(dialog)
    dialog.start_position.set_position(4400)
    dialog.start_position.snap_track.click()

    assert dialog.selected_range == (4500, 9000)
    assert dialog.start_position.time.frames.maximum() == 74
    assert dialog.start_position.time.seconds.maximum() == 59
    assert not dialog.start_position.snap_gap.isEnabled()


def test_preview_log_and_verification_never_claim_real_verification(
    qtbot: QtBot, tmp_path: Path
) -> None:
    results = (TrackResult(1, "First", TrackOutcome.PREVIEW_COMPLETE),)
    dialog = ResultsDialog(results)
    qtbot.addWidget(dialog)
    destination = tmp_path / "preview.log"
    dialog.save_log(destination)
    text = destination.read_text()

    assert "UI preview" in text
    assert "No audio was read or written" in text
    assert "AccurateRip: Not run" in text
    assert not dialog.errors_button.isEnabled()

    verification = AccurateRipResultsDialog(results)
    qtbot.addWidget(verification)

    assert "No database lookup" in verification.report.toPlainText()


def test_suspicious_positions_are_grouped_by_track(qtbot: QtBot) -> None:
    results = (
        TrackResult(
            1, "First", TrackOutcome.PREVIEW_COMPLETE, ("00:42.00", "01:10.12")
        ),
        TrackResult(2, "Second", TrackOutcome.PREVIEW_COMPLETE),
    )

    dialog = PossibleErrorsDialog(results)
    qtbot.addWidget(dialog)

    assert dialog.positions.topLevelItemCount() == 1

    item = dialog.positions.topLevelItem(0)

    assert item is not None
    assert item.childCount() == 2


def test_analyzing_dialog_finishes_and_stops_its_timer(qtbot: QtBot) -> None:
    dialog = AnalyzingDialog(track_count=2)
    qtbot.addWidget(dialog)
    dialog.start()
    dialog.timer.stop()
    dialog.advance()

    assert dialog.current_track == 2

    dialog.advance()

    assert dialog.completed
    assert dialog.result() == QDialog.DialogCode.Accepted
    assert not dialog.timer.isActive()


def test_cancelling_analysis_prevents_late_progress_updates(qtbot: QtBot) -> None:
    dialog = AnalyzingDialog(track_count=2)
    qtbot.addWidget(dialog)
    dialog.show()
    dialog.start()
    qtbot.keyClick(dialog, Qt.Key.Key_Escape)
    dialog.advance()

    assert not dialog.completed
    assert dialog.current_track == 1
    assert not dialog.timer.isActive()


def test_submission_advanced_controls_are_local_and_submit_stays_unavailable(
    qtbot: QtBot,
) -> None:
    dialog = AccurateRipSubmissionDialog(track_count=8)
    qtbot.addWidget(dialog)
    dialog.show()

    assert not dialog.advanced_panel.isVisible()

    qtbot.mouseClick(dialog.advanced_button, Qt.MouseButton.LeftButton)

    assert dialog.advanced_panel.isVisible()
    # Database Options → Proxy replaces the dialog's own proxy controls.
    groups = [box.title() for box in dialog.advanced_panel.findChildren(QGroupBox)]
    assert groups == ["AccurateRip Database"]
    assert not dialog.submit_button.isEnabled()
    # The window says why: AccurateRip takes results from two programs only.
    text = dialog.action_log.toPlainText()
    assert "only from EAC and dBpoweramp" in text
    assert "CUETools DB" in text

    qtbot.mouseClick(dialog.advanced_button, Qt.MouseButton.LeftButton)

    assert not dialog.advanced_panel.isVisible()


def test_cd_information_returns_staged_value_without_mutating_source(
    qtbot: QtBot,
) -> None:
    original = CDInformation(
        title="Original", artist="Artist", year="2001", genre="Jazz"
    )
    dialog = CDInformationDialog(original)
    qtbot.addWidget(dialog)
    dialog.show()
    dialog.title.selectAll()
    qtbot.keyClicks(dialog.title, "New title")
    dialog.various_artists.setChecked(True)

    assert dialog.information.title == "New title"
    assert dialog.information.various_artists

    qtbot.keyClick(dialog, Qt.Key.Key_Escape)

    assert original.title == "Original"
    assert not original.various_artists
    assert dialog.result() == QDialog.DialogCode.Rejected


def test_extraction_keeps_disc_numbers_and_operation_context(qtbot: QtBot) -> None:
    dialog = ExtractionDialog(
        ["Third", "Seventh"],
        track_numbers=[3, 7],
        mode="Test & Copy",
        output_format="flac",
    )
    qtbot.addWidget(dialog)
    dialog.start()
    dialog.timer.stop()

    assert dialog.copy_track.text() == "Test & Copy Track 3"
    assert dialog.filename.text().endswith("03 Third.flac")
    assert dialog.error_correction.lit_cells == 0

    dialog.skip_track()

    assert dialog.copy_track.text() == "Test & Copy Track 7"

    dialog.reject()

    assert [result.number for result in dialog.results] == [3, 7]
    assert [result.outcome for result in dialog.results] == [
        TrackOutcome.SKIPPED,
        TrackOutcome.CANCELLED,
    ]


def test_extraction_rejects_mismatched_track_identity(qtbot: QtBot) -> None:
    with pytest.raises(ValueError, match="length"):
        ExtractionDialog(["One", "Two"], track_numbers=[3])

    with pytest.raises(ValueError, match="positive"):
        ExtractionDialog(["One"], track_numbers=[0])


def test_compression_queue_deletes_only_selected_preview_entries(qtbot: QtBot) -> None:
    tasks = (
        CompressionTask("01 First.wav", "Preview album"),
        CompressionTask("02 Second.wav", "Preview album"),
        CompressionTask("03 Third.wav", "Preview album"),
    )

    dialog = CompressionQueueDialog(tasks=tasks)
    qtbot.addWidget(dialog)

    assert not dialog.delete_button.isEnabled()

    item = dialog.task_list.topLevelItem(1)

    assert item is not None

    item.setSelected(True)

    assert dialog.delete_button.isEnabled()

    dialog.remove_selected()

    assert dialog.tasks == (tasks[0], tasks[2])
    assert not dialog.delete_button.isEnabled()

    dialog.sleep_tasks.setChecked(True)

    assert dialog.sleeping

    remaining = dialog.task_list.topLevelItem(0)

    assert remaining is not None
    assert remaining.toolTip(0) == "Sleeping (UI preview)"


def test_empty_compression_queue_is_safe_to_inspect(qtbot: QtBot) -> None:
    dialog = CompressionQueueDialog()
    qtbot.addWidget(dialog)

    assert dialog.tasks == ()
    assert not dialog.delete_button.isEnabled()

    dialog.remove_selected()
    dialog.sleep_tasks.setChecked(True)

    assert dialog.tasks == ()
