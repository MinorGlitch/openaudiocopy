"""Inclusive EAC range controls and the actual selection-to-extraction workflow."""

from dataclasses import replace
from pathlib import Path

import pytest
from PySide6.QtWidgets import QDialogButtonBox, QFileDialog
from pytestqt.qtbot import QtBot
from support.audio import read_wave
from support.indexed_disc import PCM, indexed_drive, interval
from support.playback import Output
from support.windows import BlockingAudio, make_window

from openaudiocopy.core.jobs.model import JobPhase
from openaudiocopy.devices.virtual import VirtualDrive
from openaudiocopy.ui.workflows import copy_range
from openaudiocopy.ui.workflows.copy_range import CopyRangeDialog
from openaudiocopy.ui.workflows.engine_extraction import EngineExtractionDialog


@pytest.fixture(autouse=True)
def single_sector_ranges(monkeypatch: pytest.MonkeyPatch) -> None:
    # The 12-sector test disc is shorter than EAC's minimum range, and these
    # tests check single-sector ends.
    monkeypatch.setattr(copy_range, "MINIMUM_SECTORS", 0)


def test_range_snaps_use_inclusive_last_sector_and_detected_gap(qtbot: QtBot) -> None:
    dialog = CopyRangeDialog(disc_layout=indexed_drive().layout)
    qtbot.addWidget(dialog)
    assert dialog.selected_range == (0, 12)
    assert dialog.end_position.position == 11
    dialog.start_position.set_position(5)
    dialog.end_position.set_position(5)
    assert dialog.selected_range == (5, 6)
    assert dialog.buttons.button(QDialogButtonBox.StandardButton.Ok).isEnabled()
    assert dialog.total_length.text() == "0:00:00.01"
    # An end never passes the other end.
    dialog.start_position.snap_gap.click()
    assert dialog.start_position.position == 5
    dialog.start_position.set_position(0)
    dialog.end_position.snap_gap.click()
    assert dialog.end_position.position == 5
    dialog.end_position.snap_track.click()
    assert dialog.end_position.position == 7
    dialog.start_position.snap_gap.click()
    assert dialog.start_position.position == 6
    dialog.start_position.set_position(0)
    assert dialog.start_position.track.text() == "1"
    assert dialog.start_position.relative_time.text().startswith("−")


@pytest.mark.parametrize("compressed", [False, True])
def test_range_save_as_starts_real_job_without_overwriting_track_crcs(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, compressed: bool
) -> None:
    from support.encoding import decode

    window = make_window(qtbot, tmp_path)
    try:
        track = window.controller.disc.tracks[0]
        track.test_crc, track.copy_crc = "12345678", "87654321"
        extension = "flac" if compressed else "wav"
        calls = []
        path = tmp_path / f"Chosen range.{extension}"

        def save(*args: object) -> tuple[str, str]:
            calls.append(args)
            assert not window.controller.playback.service.busy
            return str(path), ""

        monkeypatch.setattr(QFileDialog, "getSaveFileName", save)
        window.controller.execute("range_compressed" if compressed else "range_wav")
        selection = window.active_dialog
        assert isinstance(selection, CopyRangeDialog)
        selection.start_position.set_position(3)
        selection.end_position.set_position(3)
        selection.accept()
        qtbot.waitUntil(
            lambda: isinstance(window.active_dialog, EngineExtractionDialog)
        )
        progress = window.active_dialog
        assert isinstance(progress, EngineExtractionDialog)
        assert not progress.skip_button.isVisible()
        qtbot.waitUntil(lambda: progress.job_result is not None, timeout=15000)
        assert (
            progress.job_result is not None
            and progress.job_result.phase == JobPhase.COMPLETED
        )
        assert len(calls) == 1 and calls[0][1] == "Save Waveform"
        assert (decode(path) if compressed else read_wave(path)) == PCM[
            3 * 2352 : 4 * 2352
        ]
        assert track.test_crc == "12345678" and track.copy_crc == "87654321"
        assert track.copy_status.startswith("Range:")
    finally:
        window.close()
        qtbot.waitUntil(lambda: not window.isVisible())


@pytest.mark.parametrize("when", ["before-save", "inside-save"])
def test_pending_shutdown_does_not_start_range_dialog_or_job(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, when: str
) -> None:
    window = make_window(qtbot, tmp_path)
    calls = []

    def save(*args: object) -> tuple[str, str]:
        calls.append(args)
        window.close()
        return str(tmp_path / "Never.wav"), ""

    monkeypatch.setattr(QFileDialog, "getSaveFileName", save)
    window.controller.execute("range_wav")
    selection = window.active_dialog
    assert isinstance(selection, CopyRangeDialog)
    selection.accept()
    if when == "before-save":
        window.close()
    qtbot.waitUntil(lambda: not window.isVisible())
    qtbot.wait(20)
    assert len(calls) == (when == "inside-save")
    assert not window.controller.engine.busy
    assert not (tmp_path / "Never.wav").exists()


def test_indices_command_discovers_then_extracts_selected_track(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    window = make_window(qtbot, tmp_path)
    try:
        window.controller.load_virtual("quick")
        window.model.check_all(False)
        window.model.tracks[2].checked = True
        monkeypatch.setattr(
            window.controller, "_choose_output_directory", lambda: tmp_path
        )
        window.controller.execute("indices_wav")
        qtbot.waitUntil(
            lambda: isinstance(window.active_dialog, EngineExtractionDialog),
            timeout=15000,
        )
        progress = window.active_dialog
        assert isinstance(progress, EngineExtractionDialog)
        qtbot.waitUntil(lambda: progress.job_result is not None, timeout=15000)
        result = progress.job_result
        assert result is not None and result.phase == JobPhase.COMPLETED
        assert [o.path.name[:5] for o in result.outputs] == ["03.01", "03.02"]
        assert [t.number for t in result.tracks] == [3]
    finally:
        window.close()
        qtbot.waitUntil(lambda: not window.isVisible())


def test_accept_waits_for_audition_to_release_before_save_as(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    window = make_window(qtbot, tmp_path)
    audio = BlockingAudio()
    window.controller.load_drive(VirtualDrive(indexed_drive().layout, audio))
    window.controller.playback.service._worker.factory = Output
    saved = []

    def save(*_args: object) -> tuple[str, str]:
        assert not window.controller.playback.service.busy
        saved.append(True)
        return str(tmp_path / "Accepted.wav"), ""

    monkeypatch.setattr(QFileDialog, "getSaveFileName", save)
    try:
        window.controller.execute("range_wav")
        dialog = window.active_dialog
        assert isinstance(dialog, CopyRangeDialog)
        dialog.start_position.set_position(3)
        dialog.end_position.set_position(3)
        dialog.play_button.click()
        qtbot.waitUntil(audio.entered.is_set)
        dialog.accept()
        qtbot.wait(50)
        assert not saved
        audio.released.set()
        qtbot.waitUntil(
            lambda: isinstance(window.active_dialog, EngineExtractionDialog)
        )
        progress = window.active_dialog
        assert isinstance(progress, EngineExtractionDialog)
        qtbot.waitUntil(lambda: progress.job_result is not None)
        assert saved == [True]
        assert read_wave(tmp_path / "Accepted.wav") == PCM[3 * 2352 : 4 * 2352]
    finally:
        audio.released.set()
        window.close()
        qtbot.waitUntil(lambda: not window.isVisible())


def test_changing_disc_after_range_accept_drops_pending_save(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    window = make_window(qtbot, tmp_path)
    saved = []
    monkeypatch.setattr(
        QFileDialog, "getSaveFileName", lambda *_: (saved.append(True) or "", "")
    )
    try:
        window.controller.execute("range_wav")
        dialog = window.active_dialog
        assert isinstance(dialog, CopyRangeDialog)
        dialog.accept()
        window.controller.load_drive(indexed_drive())
        qtbot.wait(50)
        assert not saved
        assert not window.controller.engine.busy
    finally:
        window.close()
        qtbot.waitUntil(lambda: not window.isVisible())


def test_index_audition_maps_each_file_and_clips_context(tmp_path: Path) -> None:
    from openaudiocopy.core.control import CancellationToken
    from openaudiocopy.core.jobs.runner import ExtractionJob
    from openaudiocopy.core.models.output import OutputMode
    from openaudiocopy.core.models.recovery import RecoveryReport, RecoveryStatus
    from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
    from openaudiocopy.playback.audition import saved_auditions

    drive = indexed_drive()
    plan = make_plan(
        drive.info,
        drive.layout,
        [1],
        {},
        tmp_path,
        ExtractionSettings(use_accuraterip=False),
        output_mode=OutputMode.INDICES,
    )
    result = ExtractionJob(plan, drive, CancellationToken()).run()
    track = result.tracks[0]
    report = RecoveryReport(
        status=RecoveryStatus.SUSPICIOUS, suspicious_ranges=(interval(1, 5),)
    )
    track = replace(track, passes=(replace(track.passes[0], recovery=report),))
    result = replace(result, tracks=(track,))
    choices = saved_auditions(result, plan)
    assert len(choices) == 3
    assert len({choice.path for choice in choices}) == 3
    assert all(choice.whole == interval(0, 2) for choice in choices)
    assert all(choice.suspicious == (interval(0, 2),) for choice in choices)


def test_range_progress_reports_file_crc_with_its_actual_scope(
    qtbot: QtBot, tmp_path: Path
) -> None:
    import zlib

    from openaudiocopy.core.control import CancellationToken
    from openaudiocopy.core.jobs.progress import ExtractionProgress
    from openaudiocopy.core.jobs.runner import ExtractionJob
    from openaudiocopy.core.models.output import OutputMode
    from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
    from openaudiocopy.ui.engine_bridge import EngineBridge
    from openaudiocopy.ui.extraction_context import ExtractionContext

    drive = indexed_drive()
    plan = make_plan(
        drive.info,
        drive.layout,
        [],
        {},
        tmp_path,
        ExtractionSettings(use_accuraterip=False),
        output_mode=OutputMode.RANGE,
        selection=interval(3, 10),
    )
    bridge = EngineBridge()
    dialog = EngineExtractionDialog(plan, ExtractionContext(drive=drive), bridge)
    bridge.setParent(dialog)
    try:
        result = ExtractionJob(
            plan, drive, CancellationToken(), ExtractionProgress(plan, dialog._progress)
        ).run()
        dialog._completed(result)
        lines = [dialog.status.item(i).text() for i in range(dialog.status.count())]
        assert not any(line.startswith("Track 01: Copy CRC ") for line in lines)
        assert any(
            f"{zlib.crc32(PCM[3 * 2352 : 10 * 2352]):08X}" in line for line in lines
        )
    finally:
        bridge.cancel()
        qtbot.waitUntil(lambda: not bridge.busy)
        # The timer belongs to this test's dialog, not a later worker's GC pass.
        with qtbot.waitSignal(bridge.destroyed, timeout=1000):
            dialog.deleteLater()
