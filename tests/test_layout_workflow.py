"""Layout discovery stays cancellable, media-bound and separate from metadata."""

from dataclasses import replace
from pathlib import Path
from threading import Event, get_ident

import pytest
from PySide6.QtWidgets import QDialog, QFileDialog, QPushButton
from pytestqt.qtbot import QtBot
from support.scripted_drive import ScriptedBackend
from support.subchannel import example
from support.windows import library_window, use_backend

from openaudiocopy.application.layout import discover_drive_layout
from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode
from openaudiocopy.core.layout.discovery import (
    DiscoveryProgress,
    LayoutDiscoveryResult,
    LayoutIssue,
)
from openaudiocopy.core.models.disc import DiscLayout, TrackIndex
from openaudiocopy.core.models.units import SectorAddress
from openaudiocopy.devices.hardware import HardwareService
from openaudiocopy.devices.hardware.drive import HardwareDrive, HardwareSession
from openaudiocopy.devices.virtual import (
    GeneratedPcm,
    VirtualDrive,
    demonstration_drive,
)
from openaudiocopy.ui.availability import command_reason
from openaudiocopy.ui.metadata_records import record_from_disc
from openaudiocopy.ui.models.tracks import Column
from openaudiocopy.ui.state import GapHandling, format_frames
from openaudiocopy.ui.task_runner import TaskResult
from openaudiocopy.ui.workflows.layout_discovery import LayoutDiscoveryDialog


def _enriched(layout: DiscLayout) -> LayoutDiscoveryResult:
    first, second = layout.tracks
    return LayoutDiscoveryResult(
        layout=replace(
            layout,
            tracks=(
                replace(first, pregap_known=True, indices_complete=True),
                replace(
                    second,
                    indices=(
                        TrackIndex(0, SectorAddress(3)),
                        TrackIndex(1, SectorAddress(4)),
                        TrackIndex(2, SectorAddress(6)),
                    ),
                    pregap_known=True,
                    indices_complete=True,
                ),
            ),
        ),
        issues=(),
    )


def test_service_retains_original_drive_and_checks_media_after_discovery(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    backend = ScriptedBackend()
    drive = HardwareService(backend).load(backend.info.identifier, CancellationToken())
    original = drive.layout

    def discover(
        session: HardwareSession, cancel: CancellationToken, **_kwargs: object
    ) -> LayoutDiscoveryResult:
        session.check_media(cancel)
        return _enriched(session.layout)

    monkeypatch.setattr("openaudiocopy.application.layout.detect_layout", discover)
    result = discover_drive_layout(drive, CancellationToken())
    assert result.layout.tracks[1].pregap_start == 3
    assert drive.layout is original
    assert all(connection.closed for connection in backend.connections)

    def changed(
        session: HardwareSession, _cancel: CancellationToken, **_kwargs: object
    ) -> LayoutDiscoveryResult:
        backend.snapshot = replace(backend.snapshot, generation="another-insertion")
        return _enriched(session.layout)

    monkeypatch.setattr("openaudiocopy.application.layout.detect_layout", changed)
    with pytest.raises(DeviceError) as caught:
        discover_drive_layout(drive, CancellationToken())
    assert caught.value.code == DeviceErrorCode.MEDIA_CHANGED
    assert drive.layout is original
    assert all(connection.closed for connection in backend.connections)


def test_virtual_layout_is_reported_without_running_hardware_discovery(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def unexpected(*_args: object, **_kwargs: object) -> None:
        pytest.fail("Explicit virtual layout must not run hardware probing")

    monkeypatch.setattr("openaudiocopy.application.layout.detect_layout", unexpected)
    drive = demonstration_drive()
    result = discover_drive_layout(drive, CancellationToken())
    assert result.layout is drive.layout and result.complete and not result.issues
    token = CancellationToken()
    token.cancel()
    with pytest.raises(JobCancelled):
        discover_drive_layout(drive, token)


def test_real_discovery_runs_off_ui_thread_and_applies_without_losing_metadata(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    backend = ScriptedBackend()
    drive = HardwareService(backend).load(backend.info.identifier, CancellationToken())
    worker_threads = []

    def discover(
        session: HardwareSession, cancel: CancellationToken, **_kwargs: object
    ) -> LayoutDiscoveryResult:
        worker_threads.append(get_ident())
        session.check_media(cancel)
        return _enriched(session.layout)

    monkeypatch.setattr("openaudiocopy.application.layout.detect_layout", discover)
    window = library_window(qtbot, tmp_path)
    use_backend(window.controller, backend)
    window.controller.load_drive(drive)
    disc = window.controller.disc
    disc.title = "Edited album"
    disc.tracks[1].title = "Edited track"
    disc.tracks[1].checked = False
    disc.tracks[1].copy_crc = "12345678"
    window.controller.execute("gaps_leave")
    assert disc.tracks[0].display_length_frames == 4
    window.controller._detect_gaps()
    dialog = window.active_dialog
    assert isinstance(dialog, LayoutDiscoveryDialog)
    qtbot.waitUntil(lambda: window.active_dialog is None)
    assert worker_threads and worker_threads[0] != get_ident()
    updated = window.controller.audio_drive
    assert updated is not None and updated is not drive
    assert updated.layout.tracks[1].pregap_start == 3
    assert window.controller.disc is disc
    assert disc.title == "Edited album" and disc.tracks[1].title == "Edited track"
    assert not disc.tracks[1].checked and disc.tracks[1].copy_crc == "12345678"
    assert disc.tracks[1].gap_frames == 1
    assert disc.tracks[0].display_length_frames == 3
    assert disc.tracks[0].length_frames == 4
    assert window.controller.gap_handling == GapHandling.LEAVE_OUT


@pytest.mark.parametrize(
    ("command", "starts", "lengths"),
    [
        ("gaps_previous", (3, 100), (97, 80)),
        ("gaps_leave", (3, 100), (92, 80)),
        ("gaps_next", (0, 95), (95, 85)),
    ],
)
def test_grid_and_selected_total_follow_output_policy_without_changing_toc(
    qtbot: QtBot,
    tmp_path: Path,
    command: str,
    starts: tuple[int, int],
    lengths: tuple[int, int],
) -> None:
    window = library_window(qtbot, tmp_path)
    drive = VirtualDrive(example(), GeneratedPcm())
    window.controller.load_drive(drive)
    window.controller.execute(command)
    tracks = window.controller.disc.tracks
    for row, (start, length) in enumerate(zip(starts, lengths, strict=True)):
        assert window.model.data(
            window.model.index(row, Column.START)
        ) == format_frames(start)
        assert window.model.data(
            window.model.index(row, Column.LENGTH)
        ) == format_frames(length)
        # Hundredths of a MiB, cut off as EAC shows them.
        hundredths = length * 2352 * 100 // 1048576
        assert window.model.data(window.model.index(row, Column.SIZE)) == (
            f"{hundredths // 100}.{hundredths % 100:02d} MB"
        )
    assert format_frames(sum(lengths)) in window.profiles.status.text()
    window.model.check_rows([0], False)
    assert format_frames(lengths[1]) in window.profiles.status.text()
    assert [(t.start_frames, t.length_frames) for t in tracks] == [(3, 97), (100, 80)]
    record = record_from_disc(window.controller.disc, drive.layout, b"")
    assert [(t.start, t.duration) for t in record.tracks] == [(3, 97), (100, 80)]
    assert window.controller.audio_drive is drive


def test_completed_results_cannot_apply_to_a_newly_loaded_source(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    backend = ScriptedBackend()
    first = HardwareService(backend).load(backend.info.identifier, CancellationToken())
    entered, release = Event(), Event()

    def discover(
        session: HardwareSession, cancel: CancellationToken, **_kwargs: object
    ) -> LayoutDiscoveryResult:
        entered.set()
        while not release.wait(0.01):
            cancel.check()
        return _enriched(session.layout)

    monkeypatch.setattr("openaudiocopy.application.layout.detect_layout", discover)
    window = library_window(qtbot, tmp_path)
    use_backend(window.controller, backend)
    window.controller.load_drive(first)
    window.controller._detect_gaps()
    qtbot.waitUntil(entered.is_set)
    second = demonstration_drive()
    window.controller.load_drive(second)
    disc = window.controller.disc
    disc.tracks[0].gap_frames = 42
    release.set()
    qtbot.waitUntil(lambda: window.active_dialog is None)
    assert window.controller.audio_drive is second
    assert disc.tracks[0].gap_frames == 42
    assert "discarded" in window.profiles.notice.text()


def test_create_cue_discovers_unknown_layout_before_save_as(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    backend = ScriptedBackend()
    drive = HardwareService(backend).load(backend.info.identifier, CancellationToken())
    window = library_window(qtbot, tmp_path)
    window.controller.load_drive(drive)
    destination = tmp_path / "Discovered.cue"
    stages = []

    def discover(
        session: HardwareSession, cancel: CancellationToken, **_kwargs: object
    ) -> LayoutDiscoveryResult:
        session.check_media(cancel)
        stages.append("discover")
        return _enriched(session.layout)

    def choose(*_args: object) -> tuple[str, str]:
        updated = window.controller.audio_drive
        assert updated is not None and updated.layout == _enriched(drive.layout).layout
        assert all(connection.closed for connection in backend.connections)
        stages.append("save as")
        return str(destination), ""

    monkeypatch.setattr("openaudiocopy.application.layout.detect_layout", discover)
    monkeypatch.setattr(QFileDialog, "getSaveFileName", choose)
    window.controller.execute("cue_noncompliant")
    dialog = window.active_dialog
    assert isinstance(dialog, LayoutDiscoveryDialog)
    assert dialog.include_indices
    qtbot.waitUntil(lambda: "Saved CUE sheet" in window.profiles.notice.text())
    assert stages == ["discover", "save as"]
    assert "INDEX 00 00:00:03" in destination.read_text()
    assert "INDEX 02 00:00:02" in destination.read_text()
    assert not list(tmp_path.rglob("*.wav"))


def test_create_cue_goes_on_without_the_gaps_detection_left_open(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    backend = ScriptedBackend()
    drive = HardwareService(backend).load(backend.info.identifier, CancellationToken())
    window = library_window(qtbot, tmp_path)
    window.controller.load_drive(drive)
    destination = tmp_path / "Undetermined.cue"

    def discover(
        session: HardwareSession, cancel: CancellationToken, **_kwargs: object
    ) -> LayoutDiscoveryResult:
        session.check_media(cancel)
        return LayoutDiscoveryResult(layout=session.layout, issues=())

    monkeypatch.setattr("openaudiocopy.application.layout.detect_layout", discover)
    monkeypatch.setattr(
        QFileDialog, "getSaveFileName", lambda *_args: (str(destination), "")
    )
    window.controller.execute("cue_current")
    qtbot.waitUntil(lambda: "Saved CUE sheet" in window.profiles.notice.text())

    updated = window.controller.audio_drive
    assert updated is not None
    assert all(track.gap_assumed for track in updated.layout.tracks)
    sheet = destination.read_text()
    assert "INDEX 00" not in sheet
    assert sheet.count("INDEX 01") == len(updated.layout.tracks)
    assert sheet.count("could not be determined") == len(updated.layout.tracks)
    assert all(connection.closed for connection in backend.connections)


@pytest.mark.parametrize("outcome", ["error", "cancel", "changed"])
def test_cue_discovery_never_saves_without_a_current_layout(
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    outcome: str,
) -> None:
    backend = ScriptedBackend()
    drive = HardwareService(backend).load(backend.info.identifier, CancellationToken())
    window = library_window(qtbot, tmp_path)
    window.controller.load_drive(drive)
    entered, release = Event(), Event()

    def discover(
        session: HardwareSession, cancel: CancellationToken, **_kwargs: object
    ) -> LayoutDiscoveryResult:
        entered.set()
        while not release.wait(0.01):
            cancel.check()
        if outcome == "error":
            raise OSError("Subchannel read failed")
        return _enriched(session.layout)

    def unexpected(*_args: object) -> tuple[str, str]:
        pytest.fail("Save As must not open without a current layout")

    monkeypatch.setattr("openaudiocopy.application.layout.detect_layout", discover)
    monkeypatch.setattr(QFileDialog, "getSaveFileName", unexpected)
    window.controller.execute("cue_current")
    dialog = window.active_dialog
    assert isinstance(dialog, LayoutDiscoveryDialog)
    qtbot.waitUntil(entered.is_set)
    if outcome == "cancel":
        dialog.reject()
    elif outcome == "changed":
        window.controller.load_drive(demonstration_drive())
    release.set()
    qtbot.waitUntil(lambda: window.active_dialog is None)
    qtbot.wait(20)  # Drain queued continuations; none may open Save As.
    assert not list(tmp_path.rglob("*.cue"))
    assert all(connection.closed for connection in backend.connections)


def test_cancel_waits_for_worker_cleanup_and_never_stages_results(
    qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    backend = ScriptedBackend()
    drive = HardwareService(backend).load(backend.info.identifier, CancellationToken())
    entered = []

    def discover(
        _session: HardwareSession, cancel: CancellationToken, **_kwargs: object
    ) -> LayoutDiscoveryResult:
        entered.append(True)
        cancel.wait(10)
        raise AssertionError("Cancellation did not interrupt discovery")

    monkeypatch.setattr("openaudiocopy.application.layout.detect_layout", discover)
    dialog = LayoutDiscoveryDialog(drive)
    qtbot.addWidget(dialog)
    dialog.start()
    qtbot.waitUntil(lambda: bool(entered))
    dialog.reject()
    qtbot.waitUntil(lambda: not dialog.busy)
    assert dialog.discovery is None
    assert all(connection.closed for connection in backend.connections)
    with drive.inspect(CancellationToken()):
        pass


def test_partial_results_close_and_retain_explicit_unknowns(qtbot: QtBot) -> None:
    drive = demonstration_drive()
    track = replace(drive.layout.tracks[0], pregap_known=False, indices_complete=False)
    result = LayoutDiscoveryResult(
        layout=replace(drive.layout, tracks=(track, *drive.layout.tracks[1:])),
        issues=(LayoutIssue(track.number, "No valid Q position at this boundary"),),
    )
    dialog = LayoutDiscoveryDialog(drive)
    qtbot.addWidget(dialog)
    dialog.show()
    dialog.task_finished(TaskResult(result))
    assert not dialog.isVisible()
    assert dialog.result() == QDialog.DialogCode.Accepted
    assert dialog.discovery is result
    assert not dialog.discovery.layout.tracks[0].pregap_known
    heading = dialog.heading.text()
    dialog._progress(DiscoveryProgress(track.number, "Indices", 10))
    assert dialog.heading.text() == heading


def test_closed_dialog_cannot_restart_a_scan(qtbot: QtBot) -> None:
    dialog = LayoutDiscoveryDialog(demonstration_drive())
    qtbot.addWidget(dialog)
    dialog.start()
    qtbot.waitUntil(lambda: not dialog.busy)
    assert dialog.discovery is not None
    dialog.start()
    assert not dialog.busy


def test_cancel_before_queued_start_never_opens_drive(
    qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    def unexpected(*_args: object, **_kwargs: object) -> None:
        pytest.fail("A dismissed analysis must never start")

    monkeypatch.setattr(
        "openaudiocopy.ui.workflows.layout_discovery.discover_drive_layout", unexpected
    )
    dialog = LayoutDiscoveryDialog(demonstration_drive())
    qtbot.addWidget(dialog)
    dialog.reject()
    dialog.start()
    assert not dialog.busy and dialog.discovery is None


def test_compact_dialog_shows_real_track_and_index_progress(
    qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    entered, release = Event(), Event()

    def discover(_drive: object, cancel: CancellationToken, **_kwargs: object) -> None:
        entered.set()
        while not release.wait(0.01):
            cancel.check()
        cancel.check()

    monkeypatch.setattr(
        "openaudiocopy.ui.workflows.layout_discovery.discover_drive_layout", discover
    )
    dialog = LayoutDiscoveryDialog(demonstration_drive(), include_indices=True)
    qtbot.addWidget(dialog)
    dialog.show()
    dialog.start()
    qtbot.waitUntil(entered.is_set)
    try:
        assert dialog.windowTitle() == "Detect Gaps"
        assert [b.text() for b in dialog.findChildren(QPushButton)] == ["Cancel"]
        assert dialog.width() <= 360 and dialog.height() <= 180
        dialog._progress(DiscoveryProgress(3, "Pregap", 74))
        assert dialog.heading.text() == "Detecting Pre-Track Gaps"
        assert dialog.track_label.text() == "Track  3"
        dialog._progress(DiscoveryProgress(3, "Indices", 98, index_number=2))
        assert dialog.heading.text() == "Detecting Track Indices"
        assert dialog.track_label.text() == "Track  3     Index  2"
    finally:
        dialog.reject()
        release.set()
        qtbot.waitUntil(lambda: not dialog.busy)
    assert not dialog.isVisible()


def test_f4_detects_all_gaps_without_higher_indices_and_reuses_results(
    qtbot: QtBot, tmp_path: Path
) -> None:
    window = library_window(qtbot, tmp_path)
    window.controller.load_virtual("quick")
    window.model.check_all(False)
    window.controller.disc.tracks[1].checked = True
    window.controller.execute("detect_gaps")
    assert isinstance(window.active_dialog, LayoutDiscoveryDialog)
    qtbot.waitUntil(lambda: window.active_dialog is None)
    drive = window.controller.audio_drive
    assert drive is not None
    assert drive.layout.gaps_known
    assert not any(t.indices_complete for t in drive.layout.tracks)
    assert all(t.gap_frames is not None for t in window.controller.disc.tracks)
    assert [t.number for t in window.controller.disc.tracks if t.checked] == [2]
    window.controller.execute("detect_gaps")
    assert window.active_dialog is None
    assert window.controller.audio_drive is drive


def test_cue_after_f4_discovers_higher_indices(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    window = library_window(qtbot, tmp_path)
    window.controller.load_virtual("quick")
    window.controller.execute("detect_gaps")
    qtbot.waitUntil(lambda: window.active_dialog is None)
    destination = tmp_path / "Indices.cue"
    monkeypatch.setattr(
        QFileDialog, "getSaveFileName", lambda *_args: (str(destination), "")
    )
    window.controller.execute("cue_single")
    assert isinstance(window.active_dialog, LayoutDiscoveryDialog)
    assert window.active_dialog.include_indices
    assert window.active_dialog.heading.text() == "Detecting Track Indices"
    qtbot.waitUntil(lambda: "Saved CUE sheet" in window.profiles.notice.text())
    assert "INDEX 02" in destination.read_text()


def test_track_output_with_gaps_does_not_require_a_higher_index_scan(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    window = library_window(qtbot, tmp_path)
    controller = window.controller
    controller.load_virtual("quick")
    controller.execute("detect_gaps")
    qtbot.waitUntil(lambda: window.active_dialog is None)
    controller.gap_handling = GapHandling.LEAVE_OUT
    destinations = []

    def choose() -> None:
        destinations.append(True)

    monkeypatch.setattr(controller, "_choose_output_directory", choose)
    controller.execute("copy_wav")
    assert destinations == [True]
    assert window.active_dialog is None
    drive = controller.audio_drive
    assert drive is not None
    assert not any(t.indices_complete for t in drive.layout.tracks)


def test_cd_extra_unknown_data_session_gap_does_not_block_audio_cue(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    window = library_window(qtbot, tmp_path)
    window.controller.load_virtual("extra")
    loaded = window.controller.audio_drive
    assert isinstance(loaded, HardwareDrive)
    data = replace(
        loaded.layout.tracks[-1],
        indices=(),
        pregap_known=False,
        indices_complete=False,
    )
    window.controller.audio_drive = loaded.with_layout(
        replace(loaded.layout, tracks=(*loaded.layout.tracks[:-1], data))
    )
    destination = tmp_path / "Audio.cue"
    monkeypatch.setattr(
        QFileDialog, "getSaveFileName", lambda *_args: (str(destination), "")
    )
    window.controller.execute("cue_single")
    qtbot.waitUntil(lambda: "Saved CUE sheet" in window.profiles.notice.text())
    drive = window.controller.audio_drive
    assert drive is not None
    assert not drive.layout.tracks[-1].pregap_known
    assert all(t.pregap_known for t in drive.layout.tracks[:-1])
    assert "TRACK 06 AUDIO" in destination.read_text()
    assert "TRACK 07" not in destination.read_text()


def test_shutdown_during_discovery_never_continues_to_save_as(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    entered = Event()
    backend = ScriptedBackend()
    drive = HardwareService(backend).load(backend.info.identifier, CancellationToken())

    def discover(
        _session: HardwareSession, cancel: CancellationToken, **_kwargs: object
    ) -> LayoutDiscoveryResult:
        entered.set()
        cancel.wait(10)
        raise AssertionError("Shutdown must cancel discovery")

    def unexpected(*_args: object) -> tuple[str, str]:
        pytest.fail("Shutdown must not open Save As")

    monkeypatch.setattr("openaudiocopy.application.layout.detect_layout", discover)
    monkeypatch.setattr(QFileDialog, "getSaveFileName", unexpected)
    window = library_window(qtbot, tmp_path)
    window.show()
    window.controller.load_drive(drive)
    original_disc = window.controller.disc
    window.controller.execute("cue_single")
    qtbot.waitUntil(entered.is_set)
    window.close()
    qtbot.waitUntil(lambda: not window.isVisible())
    qtbot.wait(20)
    assert window.controller.disc is original_disc
    assert window.controller.audio_drive is drive
    assert all(connection.closed for connection in backend.connections)


def test_shutdown_after_discovery_stops_queued_cue_continuation(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def unexpected(*_args: object) -> tuple[str, str]:
        pytest.fail("A queued continuation must not open Save As during shutdown")

    monkeypatch.setattr(QFileDialog, "getSaveFileName", unexpected)
    window = library_window(qtbot, tmp_path)
    window.show()
    window.controller.load_virtual("quick")
    window.controller.execute("cue_single")
    dialog = window.active_dialog
    assert isinstance(dialog, LayoutDiscoveryDialog)
    dialog.finished.connect(window.close)
    qtbot.waitUntil(lambda: not window.isVisible())
    qtbot.wait(20)
    assert window.closing


def test_gap_actions_are_available_and_preview_is_marked() -> None:
    from openaudiocopy.ui.availability import IMPLEMENTED_SETTINGS

    assert not command_reason("detect_gaps")
    assert not command_reason("test_gaps")
    assert command_reason("test_gaps", demonstration=True)
    assert command_reason("detect_gaps", demonstration=True)
    assert not any(setting.startswith("drive/gap/") for setting in IMPLEMENTED_SETTINGS)
