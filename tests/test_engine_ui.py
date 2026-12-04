"""Actual background extraction, UI events, source identity and safe shutdown."""

import threading
import wave
from dataclasses import replace
from pathlib import Path

import pytest
from PySide6.QtCore import QStandardPaths, Qt, QTimer
from PySide6.QtWidgets import QFileDialog
from pytestqt.qtbot import QtBot

from openaudiocopy.core.jobs.model import JobPhase, JobProgress, TrackStatus
from openaudiocopy.core.models.audio import GapPolicy
from openaudiocopy.core.models.disc import DiscLayout, DiscTrack, TrackIndex
from openaudiocopy.core.models.recovery import ReadMode, RecoveryQuality, RecoveryStatus
from openaudiocopy.core.models.units import (
    SampleFrameCount,
    SampleFramePosition,
    SectorAddress,
)
from openaudiocopy.devices.virtual import (
    FaultKind,
    MemoryPcm,
    ReadFault,
    VirtualDrive,
    demonstration_drive,
)
from openaudiocopy.preferences import Preferences
from openaudiocopy.ui.main_window import MainWindow
from openaudiocopy.ui.models.tracks import Column
from openaudiocopy.ui.workflows.engine_extraction import (
    EngineExtractionDialog,
    EngineResultsDialog,
)

PCM = bytes.fromhex("ff7f0080 0100ffff") * (588 * 4)


class ObservedPcm:
    def __init__(self) -> None:
        self.thread_ids: list[int] = []
        self.source = MemoryPcm(PCM)

    def read(self, start: SampleFramePosition, count: SampleFrameCount) -> bytes:
        self.thread_ids.append(threading.get_ident())
        return self.source.read(start, count)


def drive_for_ui(source: ObservedPcm, latency: float = 0.03) -> VirtualDrive:
    layout = DiscLayout(
        "ui-engine-fixture",
        (
            DiscTrack(1, SectorAddress(0), SectorAddress(4)),
            DiscTrack(3, SectorAddress(4), SectorAddress(8)),
        ),
        SectorAddress(8),
    )
    return VirtualDrive(layout, source, read_latency=latency)


@pytest.fixture
def engine_window(qtbot: QtBot, tmp_path: Path) -> MainWindow:
    window = MainWindow(settings=Preferences(tmp_path / "current.cfg"))
    qtbot.addWidget(window)
    window.show()

    return window


def test_specified_directory_is_used_without_opening_the_chooser(
    engine_window: MainWindow,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    window = engine_window
    window.controller.load_drive(drive_for_ui(ObservedPcm()))
    window.controller.settings.update(
        {"directories/mode": "specified", "directories/path": str(tmp_path)}
    )
    requests: list[tuple[object, ...]] = []

    def choose(*args: object) -> str:
        requests.append(args)
        return ""

    monkeypatch.setattr(QFileDialog, "getExistingDirectory", choose)
    window.menus.actions["copy_wav"].trigger()
    dialog = window.active_dialog

    assert isinstance(dialog, EngineExtractionDialog)
    assert dialog.plan.destination == tmp_path
    assert requests == []
    dialog.reject()


def test_output_chooser_starts_in_music_and_remembers_the_last_selection(
    engine_window: MainWindow,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    window = engine_window
    window.controller.load_drive(drive_for_ui(ObservedPcm()))
    music = tmp_path / "relocated music"
    chosen = tmp_path / "chosen output"
    chosen.mkdir()
    monkeypatch.setattr(
        QStandardPaths, "writableLocation", lambda _location: str(music)
    )
    starts: list[str] = []
    choices = iter((str(chosen), "", ""))

    def choose(_parent: object, _title: str, directory: str) -> str:
        starts.append(directory)
        return next(choices)

    monkeypatch.setattr(QFileDialog, "getExistingDirectory", choose)
    window.menus.actions["copy_wav"].trigger()
    dialog = window.active_dialog
    assert isinstance(dialog, EngineExtractionDialog)
    assert dialog.plan.destination == chosen
    dialog.reject()

    window.menus.actions["copy_wav"].trigger()
    assert window.active_dialog is None
    window.menus.actions["copy_wav"].trigger()
    assert starts == [str(music), str(chosen), str(chosen)]
    assert window.controller.settings.get("directories/path") == ""
    assert list(chosen.iterdir()) == []


def test_f5_route_writes_selected_track_and_presents_real_results(
    engine_window: MainWindow,
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = ObservedPcm()
    window = engine_window
    window.controller.load_drive(drive_for_ui(source))

    window.model.sort(Column.TRACK, Qt.SortOrder.DescendingOrder)
    window.model.check_all(False)
    window.model.check_rows([0], True)
    window.model.setData(window.model.index(0, Column.TITLE), "Edited title")

    monkeypatch.setattr(
        QFileDialog, "getExistingDirectory", lambda *_args: str(tmp_path)
    )

    window.menus.actions["copy_wav"].trigger()
    dialog = window.active_dialog

    assert isinstance(dialog, EngineExtractionDialog)
    assert dialog.plan.tracks[0].source.number == 3
    assert dialog.plan.tracks[0].title == "Edited title"

    # The command starts automatically on the next UI event.
    qtbot.waitUntil(lambda: dialog.job_result is not None)
    result = dialog.job_result

    assert result is not None and result.phase == JobPhase.COMPLETED
    assert result.tracks[0].output is not None

    with wave.open(str(result.tracks[0].output), "rb") as audio:
        assert audio.readframes(audio.getnframes()) == PCM[4 * 2352 :]

    assert window.model.tracks[0].copy_status == TrackStatus.WRITTEN.value
    assert result.tracks[0].digest is not None
    assert window.model.tracks[0].copy_crc == result.tracks[0].digest.crc32
    assert source.thread_ids and all(
        t != threading.get_ident() for t in source.thread_ids
    )

    dialog.cancel_button.click()
    qtbot.waitUntil(lambda: isinstance(window.active_dialog, EngineResultsDialog))
    results = window.active_dialog

    assert isinstance(results, EngineResultsDialog)

    text = results.report.toPlainText()

    # Sparse virtual track numbers cannot form a complete AccurateRip identity.
    assert "Copy CRC " in text and "AccurateRip: Unavailable" in text
    assert "Edited title" in text and "UI preview" not in text

    results.accept()


def test_cancel_is_responsive_and_terminal_delivery_is_on_the_ui_thread(
    engine_window: MainWindow,
    qtbot: QtBot,
    tmp_path: Path,
) -> None:
    window = engine_window
    source = ObservedPcm()
    window.controller.load_drive(drive_for_ui(source, latency=0.4))
    dialog = window.controller.start_extraction(tmp_path)
    observed: list[int] = []
    heartbeats: list[bool] = []

    timer = QTimer(window)
    timer.setInterval(1)
    timer.timeout.connect(lambda: heartbeats.append(True))

    window.controller.engine.progress.connect(
        lambda _event: observed.append(threading.get_ident())
    )
    window.controller.engine.completed.connect(
        lambda _result: observed.append(threading.get_ident())
    )

    timer.start()
    dialog.start()
    qtbot.waitUntil(lambda: len(heartbeats) >= 3)

    dialog.cancel_button.click()

    assert (
        dialog.isVisible()
    )  # Keep the worker's owner alive until it acknowledges cancellation.

    qtbot.waitUntil(lambda: dialog.job_result is not None)
    timer.stop()

    assert (
        dialog.job_result is not None and dialog.job_result.phase == JobPhase.CANCELLED
    )
    assert not window.controller.engine.busy
    assert observed and set(observed) == {threading.get_ident()}
    assert not list(tmp_path.rglob("*.wav"))
    tasks = window.controller.workspaces.current.extractions
    assert tasks is not None
    (pending,) = tasks.store.pending()
    assert not pending.can_finish
    assert pending.working.is_dir()
    tasks.discard(pending.identifier)
    assert not pending.working.exists()
    assert not list(tmp_path.rglob("*.pcm"))
    assert not tasks.store.pending()

    dialog.cancel_button.click()
    qtbot.waitUntil(lambda: isinstance(window.active_dialog, EngineResultsDialog))

    assert window.active_dialog is not None

    window.active_dialog.accept()


def test_closing_main_window_cancels_and_waits_for_worker_shutdown(
    engine_window: MainWindow,
    qtbot: QtBot,
    tmp_path: Path,
) -> None:
    window = engine_window
    window.controller.load_drive(drive_for_ui(ObservedPcm(), latency=0.4))
    dialog = window.controller.start_extraction(tmp_path)
    dialog.start()
    window.close()

    assert window.controller.engine.busy
    assert window.isVisible()

    qtbot.waitUntil(lambda: not window.controller.engine.busy)
    qtbot.waitUntil(lambda: not window.isVisible())

    assert (
        dialog.job_result is not None and dialog.job_result.phase == JobPhase.CANCELLED
    )
    assert not list(tmp_path.rglob("*.wav"))


def test_source_replacement_is_ignored_while_a_job_is_running(
    engine_window: MainWindow,
    qtbot: QtBot,
    tmp_path: Path,
) -> None:
    window = engine_window
    drive = drive_for_ui(ObservedPcm(), latency=0.2)
    window.controller.load_drive(drive)
    dialog = window.controller.start_extraction(tmp_path)
    dialog.start()
    window.controller.load_demo()
    window.controller.clear_disc()

    assert window.controller.audio_drive is drive

    with pytest.raises(RuntimeError, match="already running"):
        window.controller.start_extraction(tmp_path)

    dialog.reject()
    qtbot.waitUntil(lambda: dialog.job_result is not None)
    window.close()


def test_virtual_menu_loads_real_source_without_starting_a_job(
    engine_window: MainWindow,
) -> None:
    engine_window.menus.actions["virtual_disc"].trigger()

    from openaudiocopy.ui.workflows.virtual_disc import VirtualDiscDialog

    chooser = engine_window.active_dialog
    assert isinstance(chooser, VirtualDiscDialog)
    chooser.album.setCurrentIndex(1)
    chooser.accept()
    assert engine_window.controller.audio_drive is not None
    assert engine_window.model.rowCount() == 6
    assert "Virtual CD drive" in engine_window.drive.selector.currentText()
    assert not engine_window.controller.engine.busy


def test_job_progress_from_another_job_does_not_change_dialog(
    engine_window: MainWindow, tmp_path: Path
) -> None:
    engine_window.controller.load_virtual("quick")
    dialog = engine_window.controller.start_extraction(tmp_path)
    original = dialog.track_label.text()
    unrelated = JobProgress(
        "other-job",
        1,
        JobPhase.READING,
        99,
        SampleFrameCount(0),
        SampleFrameCount(1),
        0,
        3,
        "Unrelated job",
    )
    engine_window.controller.engine.progress.emit(unrelated)

    assert dialog.track_label.text() == original

    dialog.reject()


def test_ui_freezes_offset_and_gap_settings_for_real_extraction(
    engine_window: MainWindow,
    qtbot: QtBot,
    tmp_path: Path,
) -> None:
    window = engine_window
    layout = drive_for_ui(ObservedPcm(), latency=0).layout
    second = replace(layout.tracks[1], indices=(TrackIndex(0, SectorAddress(3)),))
    layout = replace(layout, tracks=(layout.tracks[0], second))

    window.controller.load_drive(VirtualDrive(layout, MemoryPcm(PCM)))
    window.model.check_all(False)
    window.model.check_rows([1], True)

    window.controller.settings.update({"drive/offset/read_samples": 1})
    window.menus.actions["gaps_next"].trigger()

    dialog = window.controller.start_extraction(tmp_path)

    assert dialog.plan.settings.read_offset_frames == 1
    assert dialog.plan.settings.gap_policy == GapPolicy.NEXT

    window.controller.settings.update({"drive/offset/read_samples": -1})
    dialog.start()
    qtbot.waitUntil(lambda: dialog.job_result is not None)
    result = dialog.job_result

    assert result is not None and result.phase == JobPhase.COMPLETED
    assert result.tracks[0].output is not None

    with wave.open(str(result.tracks[0].output), "rb") as audio:
        assert audio.readframes(audio.getnframes()) == PCM[3 * 2352 + 4 :] + bytes(4)

    assert result.tracks[0].missing_ranges
    assert window.model.tracks[1].gap_frames == 1

    dialog.accept()
    qtbot.waitUntil(lambda: isinstance(window.active_dialog, EngineResultsDialog))

    assert window.active_dialog is not None

    window.active_dialog.accept()


@pytest.mark.parametrize("state", ["Verified", "Mismatched", "Absent", "Incomplete"])
def test_saved_response_plan_displays_its_actual_verification_state(
    engine_window: MainWindow,
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    state: str,
) -> None:
    window = engine_window
    window.controller.load_drive(demonstration_drive(read_latency=0))
    window.model.check_all(False)
    window.model.check_rows([0], True)
    fixture = Path(__file__).parent / "fixtures/accuraterip/virtual-disc.bin"
    data = bytearray(fixture.read_bytes())

    if state == "Mismatched":
        data[14] ^= 1  # First track's v1 record; the second block holds v2.
        data[54] ^= 1
    elif state == "Absent":
        data.clear()
    elif state == "Incomplete":
        data.pop()

    path = tmp_path / "local-response.bin"
    path.write_bytes(data)
    plan = replace(window.controller._plan_output(tmp_path), accuraterip_file=path)
    monkeypatch.setattr(
        window.controller, "_plan_output", lambda *_args, **_kwargs: plan
    )
    dialog = window.controller.start_extraction(tmp_path)
    window.controller.settings.update({"drive/offset/accuraterip": False})
    assert dialog.plan.settings.use_accuraterip

    qtbot.waitUntil(lambda: dialog.job_result is not None)
    result = dialog.job_result

    assert result is not None and result.phase == JobPhase.COMPLETED
    assert result.tracks[0].accuraterip.status.value == state
    assert any(
        state.lower() in dialog.status.item(i).text().lower()
        for i in range(dialog.status.count())
    )

    dialog.accept()
    qtbot.waitUntil(lambda: isinstance(window.active_dialog, EngineResultsDialog))
    report = window.active_dialog

    assert isinstance(report, EngineResultsDialog)
    expected_line = {
        "Verified": "Accurately ripped (confidence",
        "Mismatched": "Cannot be verified as accurate",
        "Absent": "Track not present in AccurateRip database",
    }.get(state, f"AccurateRip: {state}")
    assert expected_line in report.report.toPlainText()

    report.accept()


def test_disabled_accuraterip_setting_is_frozen_before_reading(
    engine_window: MainWindow, tmp_path: Path
) -> None:
    engine_window.controller.load_virtual("quick")
    engine_window.controller.settings.update({"drive/offset/accuraterip": False})
    dialog = engine_window.controller.start_extraction(tmp_path)

    assert not dialog.plan.settings.use_accuraterip

    dialog.reject()


def test_secure_preferences_drive_real_recovery_and_frozen_ui_results(
    engine_window: MainWindow,
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    window = engine_window
    window.controller.settings.update(
        {
            "drive/extraction/mode": "secure",
            "extraction/recovery_quality": "low",
            "drive/extraction/c2_errors": True,
            "drive/extraction/audio_cache": True,
            "drive/extraction/accurate_stream": True,
        }
    )
    window.controller.load_drive(
        demonstration_drive(
            read_latency=0.002,
            # With C2 one unflagged read is accepted, so the wrong frame of
            # the first read is flagged as a drive would report it.
            faults=(
                ReadFault(
                    1,
                    FaultKind.CORRUPT,
                    corrupt_frames=(100,),
                    c2_masks=((100, 0xF),),
                ),
            ),
        )
    )
    window.model.check_all(False)
    window.model.check_rows([0], True)
    plan = replace(
        window.controller._plan_output(tmp_path),
        accuraterip_file=Path(__file__).parent
        / "fixtures/accuraterip/virtual-disc.bin",
    )
    monkeypatch.setattr(
        window.controller, "_plan_output", lambda *_args, **_kwargs: plan
    )
    dialog = window.controller.start_extraction(tmp_path)

    assert dialog.plan.settings.read_mode == ReadMode.SECURE
    assert dialog.plan.settings.secure.quality == RecoveryQuality.LOW
    assert not dialog.plan.settings.secure.align_reads
    assert (
        dialog.plan.settings.secure.bypass_cache and dialog.plan.settings.secure.use_c2
    )

    window.controller.settings.update(
        {"drive/extraction/mode": "burst", "extraction/recovery_quality": "high"}
    )
    recovery_messages: list[str] = []
    window.controller.engine.progress.connect(
        lambda _event: recovery_messages.append(dialog.recovery_label.text())
    )
    dialog.start()
    qtbot.waitUntil(lambda: dialog.job_result is not None)
    result = dialog.job_result

    assert result is not None and result.phase == JobPhase.COMPLETED
    assert result.tracks[0].recovery.status == RecoveryStatus.RECOVERED
    assert result.tracks[0].accuraterip.status.value == "Verified"
    assert dialog.plan.settings.secure.quality == RecoveryQuality.LOW
    assert any("Read attempt" in message for message in recovery_messages)
    assert dialog.recovery_label.text() == ""

    dialog.accept()
    qtbot.waitUntil(lambda: isinstance(window.active_dialog, EngineResultsDialog))
    results = window.active_dialog

    assert isinstance(results, EngineResultsDialog)

    text = results.report.toPlainText()

    assert "Secure reading:" not in text
    assert "Copy OK" in text
    assert "Accurately ripped (confidence" in text

    results.accept()


def test_secure_retries_remain_cancellable_from_the_ui(
    engine_window: MainWindow,
    qtbot: QtBot,
    tmp_path: Path,
) -> None:
    window = engine_window
    window.controller.settings.update(
        {
            "drive/extraction/mode": "secure",
            "extraction/recovery_quality": "high",
            "drive/extraction/c2_errors": True,
        }
    )
    window.controller.load_drive(
        demonstration_drive(
            read_latency=0.03,
            faults=tuple(
                ReadFault(i, FaultKind.C2_ERROR, c2_masks=((100, 0xF),))
                for i in range(1, 65)
            ),
        )
    )

    dialog = window.controller.start_extraction(tmp_path)
    dialog.start()
    qtbot.waitUntil(lambda: "Read attempt" in dialog.recovery_label.text())

    dialog.cancel_button.click()
    qtbot.waitUntil(lambda: dialog.job_result is not None)

    result = dialog.job_result

    assert result is not None and result.phase == JobPhase.CANCELLED
    # High quality allows one ordinary read and eighty rereads of the block.
    assert 1 < result.tracks[0].recovery.read_commands < 1 + 80
    assert result.tracks[0].recovery.c2_marked_frames > 0
    # The interrupted block had no confirmed audio yet and is recorded as such.
    recovery = result.tracks[0].recovery
    assert recovery.status == RecoveryStatus.SUSPICIOUS
    assert recovery.suspicious_ranges == recovery.reread_ranges != ()
    assert not list(tmp_path.rglob("*.wav"))

    window.close()


@pytest.mark.parametrize("mode", ["fast", "paranoid"])
def test_fast_and_paranoid_reach_the_reading_settings(
    engine_window: MainWindow,
    mode: str,
) -> None:
    from openaudiocopy.ui.reading_settings import MODES

    engine_window.controller.load_virtual("quick")
    engine_window.controller.settings.update({"drive/extraction/mode": mode})
    assert MODES[mode].label == mode.capitalize()
