"""Independent selection lifecycle probes, with blocked native-style reads."""

from dataclasses import replace
from pathlib import Path
from threading import Event

import pytest
from core.test_selected_extraction import PCM, indexed_drive, interval, read_wave
from playback.test_playback import Output
from PySide6.QtWidgets import QFileDialog
from pytestqt.qtbot import QtBot
from test_selected_extraction_ui import make_window

from openaudiocopy.core.models.units import SampleFrameCount, SampleFramePosition
from openaudiocopy.devices.virtual import VirtualDrive
from openaudiocopy.ui.workflows.copy_range import CopyRangeDialog
from openaudiocopy.ui.workflows.engine_extraction import EngineExtractionDialog


class BlockingAudio:
    def __init__(self) -> None:
        self.entered = Event()
        self.released = Event()

    def read(self, start: SampleFramePosition, count: SampleFrameCount) -> bytes:
        self.entered.set()
        assert self.released.wait(5)
        return PCM[start * 4 : (start + count) * 4]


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
        status=RecoveryStatus.UNRESOLVED, unresolved_ranges=(interval(1, 5),)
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
