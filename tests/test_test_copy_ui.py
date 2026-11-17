"""Real commands, history, output failures and exported extraction logs."""

from dataclasses import replace
from pathlib import Path

import pytest
from metadata.test_ui import window_for
from pytestqt.qtbot import QtBot

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import JobPhase, PassComparison, TrackStatus
from openaudiocopy.core.models.checksums import ChecksumPurpose
from openaudiocopy.core.models.operation import ExtractionOperation
from openaudiocopy.library.repository import Library
from openaudiocopy.outputs.logfile import read_report
from openaudiocopy.ui.metadata_records import record_from_disc
from openaudiocopy.ui.workflows.engine_extraction import (
    EngineExtractionDialog,
    EngineResultsDialog,
)


@pytest.mark.parametrize(
    "command",
    [
        "test_tracks",
        "test_copy_wav",
        "test_copy_compressed",
        "test_image_wav",
        "test_image_compressed",
    ],
)
def test_commands_run_passes_persist_results_and_export_same_log(
    qtbot: QtBot, tmp_path: Path, command: str
) -> None:
    window, _ = window_for(qtbot, tmp_path)
    controller = window.controller
    controller.settings.update(
        {"directories/mode": "specified", "directories/path": str(tmp_path)}
    )
    controller.disc.tracks[0].copy_crc = "11223344"
    controller.execute(command)
    dialog = window.active_dialog
    assert isinstance(dialog, EngineExtractionDialog)
    assert not window.menus.actions[command].property("unimplemented")
    dialog.start()
    qtbot.waitUntil(lambda: dialog.job_result is not None, timeout=15000)
    result = dialog.job_result
    assert result is not None and result.phase == JobPhase.COMPLETED, result
    # This small read-only fixture has no tray mechanism. The full virtual
    # workspace exercises supported locking through the hardware interfaces.
    assert result.warnings == (
        "Drive tray locking is unavailable.",
        "The drive's read-speed request was not accepted.",
    )
    assert all(t.test_crc for t in controller.disc.tracks)
    if command == "test_tracks":
        assert controller.disc.tracks[0].copy_crc == "11223344"
        assert not result.outputs
    else:
        assert all(t.test_crc == t.copy_crc for t in controller.disc.tracks)
        assert all(
            "Written" in t.copy_status and "Match" in t.copy_status
            for t in controller.disc.tracks
        )
        assert len(result.outputs) == (1 if "image" in command else 2)
    library = Library(controller.persistence.library_location())
    assert library.count() == 1
    stored = library.get(library.list_discs()[0][0])
    assert ChecksumPurpose.TEST in {c.purpose for c in stored.checksums}
    if command != "test_tracks":
        assert ChecksumPurpose.COPY in {c.purpose for c in stored.checksums}
    report = EngineResultsDialog(result, window)
    qtbot.addWidget(report)
    saved = tmp_path / "saved.log"
    report.save_log(saved)
    assert result.log_path and saved.read_bytes() == result.log_path.read_bytes()
    dialog.accept()


def test_output_failure_remains_visible_beside_matching_reads(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    window, _ = window_for(qtbot, tmp_path)

    def fail(*args: object) -> tuple[Path, ...]:
        raise OSError("output publication failed")

    monkeypatch.setattr("openaudiocopy.outputs.audio.publish_files", fail)
    dialog = window.controller.start_extraction(
        tmp_path, operation=ExtractionOperation.TEST_COPY
    )
    dialog.start()
    qtbot.waitUntil(lambda: dialog.job_result is not None)
    result = dialog.job_result
    assert result is not None and result.phase == JobPhase.FAILED
    assert result.tracks[0].comparison == PassComparison.MATCH
    assert result.tracks[0].status == TrackStatus.FAILED
    assert not result.outputs
    text = window.controller.disc.tracks[0].copy_status
    assert "Failed" in text and "Match" in text
    assert result.log_path and "File write error" in read_report(result.log_path)
    dialog.accept()


def test_checksum_persistence_preserves_concurrent_library_metadata(
    qtbot: QtBot, tmp_path: Path
) -> None:
    window, _ = window_for(qtbot, tmp_path)
    controller = window.controller
    drive = controller.audio_drive
    assert drive is not None
    seed = record_from_disc(controller.disc, drive.layout, b"")
    library = Library(controller.persistence.library_location())
    library.save_metadata(seed, CancellationToken())
    dialog = controller.start_extraction(
        tmp_path, operation=ExtractionOperation.TEST_COPY
    )
    edited = replace(
        seed, metadata=replace(seed.metadata, title="Edited after planning")
    )
    library.save_metadata(edited, CancellationToken())
    dialog.start()
    qtbot.waitUntil(lambda: dialog.job_result is not None)
    stored = library.get(seed.identifier)
    assert stored.metadata.title == "Edited after planning"
    assert len(stored.checksums) >= 8
    dialog.accept()
