"""F3 integration, ownership, cancellation and playback without an audio device."""

from dataclasses import replace
from pathlib import Path
from threading import Event

import pytest
from core.test_gap_silence import gap_drive
from hardware.fakes import FakeBackend, full_toc
from playback.test_playback import player
from pytestqt.qtbot import QtBot

from openaudiocopy.application.gaps import analyze_drive_gaps
from openaudiocopy.core.analysis.gaps import GapStatus
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import AudioDrive
from openaudiocopy.core.layout.discovery import LayoutDiscoveryResult
from openaudiocopy.core.models.disc import TrackIndex
from openaudiocopy.core.models.recovery import ReadMode, SecureSettings
from openaudiocopy.core.models.units import SampleFrameOffset, SectorAddress
from openaudiocopy.demo.catalog import Scenario
from openaudiocopy.devices.hardware.service import HardwareService
from openaudiocopy.devices.virtual import VirtualDrive
from openaudiocopy.external.http import HttpxTransport
from openaudiocopy.preferences import Preferences
from openaudiocopy.ui.main_window import MainWindow
from openaudiocopy.ui.reading_settings import ReadingSettings
from openaudiocopy.ui.workflows.gap_silence import GapSilenceDialog

SETTINGS = ReadingSettings(
    ReadMode.SEQUENTIAL, SampleFrameOffset(0), SecureSettings(), "Test"
)


def test_f3_discovers_then_analyses_all_tracks_without_changing_metadata(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def forbidden(*_args: object, **_kwargs: object) -> None:
        pytest.fail("Gap analysis attempted network access")

    monkeypatch.setattr(HttpxTransport, "get", forbidden)
    window = MainWindow(settings=Preferences(tmp_path / "current.cfg"))
    qtbot.addWidget(window)
    window.show()
    controller = window.controller
    controller.load_virtual("quick", Scenario.GAP_AUDIO)
    window.model.check_all(False)
    before = [(t.title, t.test_crc, t.copy_crc) for t in controller.disc.tracks]
    assert (
        controller.audio_drive is not None
        and not controller.audio_drive.layout.gaps_known
    )
    assert not window.menus.actions["test_gaps"].property("unimplemented")
    controller.execute("test_gaps")
    qtbot.waitUntil(
        lambda: isinstance(window.active_dialog, GapSilenceDialog), timeout=10000
    )
    dialog = window.active_dialog
    assert isinstance(dialog, GapSilenceDialog)
    qtbot.waitUntil(lambda: dialog.analysis is not None, timeout=15000)
    assert dialog.table.topLevelItemCount() == 6
    assert (
        dialog.analysis is not None
        and dialog.analysis.gaps[0].status == GapStatus.SOUND
    )
    assert dialog._rows[1].text(2) == "50.0%"
    assert dialog._rows[3].text(4) == "No gap"
    assert dialog.close_button.text() == "Close"
    assert before == [(t.title, t.test_crc, t.copy_crc) for t in controller.disc.tracks]
    assert not any(t.checked for t in controller.disc.tracks)
    dialog.reject()


def test_audition_outputs_only_selected_gap_with_the_measured_correction(
    qtbot: QtBot,
) -> None:
    with player(qtbot) as (service, outputs):
        drive = gap_drive()
        dialog = GapSilenceDialog(
            drive,
            replace(SETTINGS, correction=SampleFrameOffset(1)),
            service,
            lambda: True,
        )
        qtbot.addWidget(dialog)
        dialog.show()
        dialog.start()
        qtbot.waitUntil(lambda: dialog.analysis is not None)
        dialog.table.setCurrentItem(dialog._rows[2])
        assert dialog.play_button.isEnabled()
        dialog.play_button.click()
        qtbot.waitUntil(lambda: bool(outputs) and not service.busy)
        pcm = outputs[0].pcm
        assert len(pcm) == 2352
        assert pcm[586 * 4 : 587 * 4] == b"\x00\x00\x00\x80"
        assert not any(pcm[: 586 * 4]) and not any(pcm[587 * 4 :])
        dialog.reject()


def test_cancel_waits_for_reader_and_does_not_publish_partial_results(
    qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    entered, release = Event(), Event()
    drive = gap_drive()

    def blocked(_drive: object, cancel: CancellationToken, **_kwargs: object) -> object:
        entered.set()
        assert release.wait(3)
        cancel.check()
        return analyze_drive_gaps(drive, cancel)

    monkeypatch.setattr(
        "openaudiocopy.ui.workflows.gap_silence.analyze_drive_gaps", blocked
    )
    with player(qtbot) as (service, _outputs):
        dialog = GapSilenceDialog(drive, SETTINGS, service, lambda: True)
        qtbot.addWidget(dialog)
        dialog.show()
        dialog.start()
        qtbot.waitUntil(entered.is_set)
        dialog.reject()
        assert dialog.isVisible() and dialog.busy
        release.set()
        qtbot.waitUntil(lambda: not dialog.isVisible())
        assert dialog.analysis is None and not dialog.busy


def test_changed_disc_discards_finished_results(qtbot: QtBot) -> None:
    current = True
    with player(qtbot) as (service, _outputs):
        dialog = GapSilenceDialog(gap_drive(), SETTINGS, service, lambda: current)
        qtbot.addWidget(dialog)
        dialog.show()
        dialog.start()
        current = False
        qtbot.waitUntil(lambda: not dialog.busy)
        assert dialog.analysis is None
        assert not dialog.play_button.isEnabled()
        assert "changed" in dialog.message.text()
        dialog.reject()


def test_close_waits_for_audition_drive_release(qtbot: QtBot) -> None:
    entered, release = Event(), Event()
    original = gap_drive()

    class BlockingPcm:
        blocked = False

        def read(self, start: object, count: int) -> bytes:
            if self.blocked:
                entered.set()
                assert release.wait(3)
            return bytes(count * 4)

    source = BlockingPcm()
    drive = VirtualDrive(original.layout, source)
    with player(qtbot) as (service, _outputs):
        dialog = GapSilenceDialog(drive, SETTINGS, service, lambda: True)
        qtbot.addWidget(dialog)
        dialog.show()
        dialog.start()
        qtbot.waitUntil(lambda: dialog.analysis is not None)
        source.blocked = True
        dialog.play()
        qtbot.waitUntil(entered.is_set)
        dialog.close()
        assert dialog.isVisible() and service.busy
        release.set()
        qtbot.waitUntil(lambda: not dialog.isVisible())
        assert not service.busy


def test_queued_playback_cannot_interrupt_analysis(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    entered, release = Event(), Event()
    drive = gap_drive()

    def blocked(_drive: object, cancel: CancellationToken, **_kwargs: object) -> object:
        entered.set()
        assert release.wait(3)
        cancel.check()
        return analyze_drive_gaps(drive, cancel)

    monkeypatch.setattr(
        "openaudiocopy.ui.workflows.gap_silence.analyze_drive_gaps", blocked
    )
    window = MainWindow(settings=Preferences(tmp_path / "current.cfg"))
    qtbot.addWidget(window)
    window.show()
    controller = window.controller
    controller.load_drive(drive)
    controller.execute("test_gaps")
    qtbot.waitUntil(entered.is_set)
    dialog = window.active_dialog
    assert isinstance(dialog, GapSilenceDialog)
    try:
        controller.transport("play")
        controller.execute("test_gaps")
        assert not controller.playback.service.busy
        assert window.active_dialog is dialog
    finally:
        release.set()
    qtbot.waitUntil(lambda: dialog.analysis is not None)
    dialog.reject()


def test_partial_gap_discovery_still_reports_unknown_gaps(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    window = MainWindow(settings=Preferences(tmp_path / "current.cfg"))
    qtbot.addWidget(window)
    window.show()
    controller = window.controller
    controller.load_virtual("quick")
    assert controller.audio_drive is not None
    original = controller.audio_drive.layout
    layout = replace(
        original,
        tracks=(
            original.tracks[0],
            *(replace(t, pregap_known=True) for t in original.tracks[1:]),
        ),
    )
    monkeypatch.setattr(
        "openaudiocopy.ui.workflows.layout_discovery.discover_drive_layout",
        lambda *_args, **_kwargs: LayoutDiscoveryResult(layout, ()),
    )
    controller.execute("test_gaps")
    qtbot.waitUntil(lambda: isinstance(window.active_dialog, GapSilenceDialog))
    dialog = window.active_dialog
    assert isinstance(dialog, GapSilenceDialog)
    qtbot.waitUntil(lambda: dialog.analysis is not None)
    assert dialog._rows[1].text(4) == "Inconclusive"
    assert dialog._rows[1].text(2) == "—"
    assert not dialog.play_button.isEnabled()
    dialog.reject()


@pytest.mark.parametrize("boundary_found", [True, False])
def test_f3_discovers_data_boundary_needed_for_known_audio_gap(
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    boundary_found: bool,
) -> None:
    backend = FakeBackend()
    backend.raw = bytes(8 * 2352)
    backend.snapshot = replace(
        backend.snapshot,
        toc=full_toc(((1, 2, False), (2, 6, True))),
    )
    drive = HardwareService(backend).load(backend.info.identifier, CancellationToken())
    audio, data = drive.layout.tracks
    partial = replace(
        drive.layout,
        tracks=(
            replace(
                audio,
                indices=(TrackIndex(0, SectorAddress(0)),),
                pregap_known=True,
            ),
            data,
        ),
    )
    assert not data.pregap_known
    drive = drive.with_layout(partial)
    discovery_calls: list[AudioDrive] = []

    def discover(
        source: AudioDrive,
        cancel: CancellationToken,
        *,
        include_indices: bool,
        **_kwargs: object,
    ) -> LayoutDiscoveryResult:
        cancel.check()
        assert not include_indices
        discovery_calls.append(source)
        layout = source.layout
        if boundary_found:
            layout = replace(
                layout,
                tracks=(
                    layout.tracks[0],
                    replace(
                        layout.tracks[1],
                        indices=(TrackIndex(0, SectorAddress(4)),),
                        pregap_known=True,
                    ),
                ),
            )
        return LayoutDiscoveryResult(layout=layout, issues=())

    monkeypatch.setattr(
        "openaudiocopy.ui.workflows.layout_discovery.discover_drive_layout", discover
    )
    preferences = Preferences(tmp_path / "current.cfg")
    preferences.update({"drive/extraction/mode": "burst"})
    window = MainWindow(settings=preferences)
    qtbot.addWidget(window)
    window.show()
    window.controller.load_drive(drive)
    window.controller.execute("test_gaps")

    qtbot.waitUntil(lambda: isinstance(window.active_dialog, GapSilenceDialog))
    dialog = window.active_dialog
    assert isinstance(dialog, GapSilenceDialog)
    qtbot.waitUntil(lambda: dialog.analysis is not None)
    assert discovery_calls == [drive]
    assert dialog.analysis is not None
    assert len(dialog.analysis.gaps) == 1
    result = dialog.analysis.gaps[0]
    if boundary_found:
        assert result.status == GapStatus.SILENT
        assert result.measurement is not None and result.measurement.complete
        assert result.measurement.observed_frames == 1176
        assert result.measurement.silent_frames == 1176
    else:
        assert result.status == GapStatus.INCONCLUSIVE
        assert result.measurement is None
        assert backend.reads == 0
    dialog.reject()
