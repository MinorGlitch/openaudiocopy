"""The hidden-audio action discovers first, then auditions or copies its range."""

from pathlib import Path

import pytest
from pytestqt.qtbot import QtBot

from openaudiocopy.application.layout import discover_drive_layout
from openaudiocopy.core.analysis.gaps import GapStatus
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode
from openaudiocopy.core.models.disc import DiscLayout, DiscTrack, TrackIndex
from openaudiocopy.core.models.output import OutputMode
from openaudiocopy.core.models.units import SectorAddress, SectorCount
from openaudiocopy.demo.backend import DemoBackend, DemoConnection
from openaudiocopy.demo.catalog import Album, Scenario
from openaudiocopy.devices.hardware.service import HardwareService
from openaudiocopy.preferences import Preferences
from openaudiocopy.ui.main_window import MainWindow
from openaudiocopy.ui.workflows.hidden_audio import HiddenAudioDialog


class ZeroStartAlbum(Album):
    @property
    def layout(self) -> DiscLayout:
        return DiscLayout(
            media_id="zero-start",
            tracks=(
                DiscTrack(
                    number=1,
                    start=SectorAddress(0),
                    end=SectorAddress(1000),
                    indices=(
                        TrackIndex(0, SectorAddress(-150)),
                        TrackIndex(1, SectorAddress(0)),
                    ),
                ),
            ),
            lead_out=SectorAddress(1000),
        )


def test_menu_can_find_hidden_audio_when_ordinary_calibration_fails(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    read = DemoConnection.read_subchannel

    def shifted(
        self: DemoConnection,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
    ) -> bytes:
        return read(self, SectorAddress(start - 3), count, cancel)

    monkeypatch.setattr(DemoConnection, "read_subchannel", shifted)

    def no_positions(*_args: object, **_kwargs: object) -> None:
        raise DeviceError(DeviceErrorCode.UNSUPPORTED, "Methods B/C unavailable")

    monkeypatch.setattr(DemoConnection, "position_samples", no_positions)
    backend = DemoBackend(
        ZeroStartAlbum("zero", "Zero start", (13,)), Scenario.HTOA_NEGATIVE, fast=True
    )
    hardware = HardwareService(backend)
    drive = hardware.load(backend.info.identifier, CancellationToken())
    ordinary = discover_drive_layout(drive, CancellationToken(), include_indices=False)
    assert not ordinary.layout.tracks[0].pregap_known

    window = MainWindow(settings=Preferences(tmp_path / "current.cfg"))
    qtbot.addWidget(window)
    window.show()
    controller = window.controller
    controller.hardware = hardware
    controller.load_drive(drive)
    controller.disc.title = "Unsaved title"
    window.model.check_all(False)
    messages = []
    monkeypatch.setattr(controller, "_message", lambda *args: messages.append(args))
    window.menus.actions["hidden_audio"].trigger()
    qtbot.waitUntil(
        lambda: isinstance(window.active_dialog, HiddenAudioDialog) or bool(messages),
        timeout=10000,
    )
    assert not messages
    dialog = window.active_dialog
    assert isinstance(dialog, HiddenAudioDialog)
    qtbot.waitUntil(lambda: dialog.analysis is not None, timeout=10000)
    assert controller.audio_drive is not None
    first = controller.audio_drive.layout.tracks[0]
    assert first.pregap_known and first.pregap_start == -150
    assert controller.audio_drive.layout.toc_hash == drive.layout.toc_hash
    assert controller.disc.title == "Unsaved title"
    assert not any(track.checked for track in controller.disc.tracks)
    assert dialog.copy_wav.isEnabled() and dialog.copy_encoded.isEnabled()
    assert dialog.analysis is not None
    measured = dialog.analysis.gaps[0].measurement
    assert measured is not None and measured.complete
    assert "Silent" in window.hidden_audio.summary.text()
    dialog.reject()


@pytest.mark.parametrize("detect_first", [False, True])
def test_unreadable_negative_positions_remain_inconclusive_after_f4(
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    detect_first: bool,
) -> None:
    read = DemoConnection.read_subchannel

    def no_negative_positions(
        self: DemoConnection,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
    ) -> bytes:
        if start < 0:
            raise DeviceError(DeviceErrorCode.UNSUPPORTED, "Negative Q unavailable")
        return read(self, start, count, cancel)

    monkeypatch.setattr(DemoConnection, "read_subchannel", no_negative_positions)
    backend = DemoBackend(
        ZeroStartAlbum("zero", "Zero start", (13,)), Scenario.HTOA_NEGATIVE, fast=True
    )
    hardware = HardwareService(backend)
    drive = hardware.load(backend.info.identifier, CancellationToken())
    window = MainWindow(settings=Preferences(tmp_path / "current.cfg"))
    qtbot.addWidget(window)
    window.show()
    controller = window.controller
    controller.hardware = hardware
    controller.load_drive(drive)
    if detect_first:
        controller.execute("detect_gaps")
        qtbot.waitUntil(lambda: window.active_dialog is None, timeout=10000)
        assert controller.audio_drive is not None
        assert controller.audio_drive.layout.tracks[0].pregap_known

    controller.execute("hidden_audio")
    qtbot.waitUntil(lambda: isinstance(window.active_dialog, HiddenAudioDialog))
    dialog = window.active_dialog
    assert isinstance(dialog, HiddenAudioDialog)
    qtbot.waitUntil(lambda: dialog.analysis is not None, timeout=10000)
    assert dialog.analysis is not None
    gap = dialog.analysis.gaps[0]
    assert gap.status == GapStatus.INCONCLUSIVE
    assert gap.extent is None
    assert not dialog.play_button.isEnabled()
    assert not dialog.copy_wav.isEnabled()
    assert not dialog.copy_encoded.isEnabled()
    assert controller.audio_drive is not None
    assert not controller.audio_drive.layout.tracks[0].pregap_known
    assert controller.audio_drive.layout.toc_hash == drive.layout.toc_hash
    dialog.reject()


@pytest.mark.parametrize("compressed", [False, True])
def test_action_updates_layout_and_copies_only_hidden_audio(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, compressed: bool
) -> None:
    monkeypatch.setenv("OPENAUDIOCOPY_VIRTUAL_FAST", "1")
    window = MainWindow(settings=Preferences(tmp_path / "current.cfg"))
    qtbot.addWidget(window)
    window.show()
    controller = window.controller
    controller.load_virtual("quick", Scenario.HTOA_NEGATIVE)
    controller.disc.title = "Unsaved title"
    window.model.check_all(False)
    assert controller.audio_drive is not None
    toc = controller.audio_drive.layout.toc_hash
    copies = []
    monkeypatch.setattr(
        controller,
        "start_extraction",
        lambda *args, **kwargs: copies.append((args, kwargs)),
    )
    monkeypatch.setattr(
        "openaudiocopy.ui.workflows.range_extraction.QFileDialog.getSaveFileName",
        lambda *_args: (str(tmp_path / "Hidden"), ""),
    )
    controller.execute("hidden_audio")
    qtbot.waitUntil(
        lambda: isinstance(window.active_dialog, HiddenAudioDialog), timeout=10000
    )
    dialog = window.active_dialog
    assert isinstance(dialog, HiddenAudioDialog)
    qtbot.waitUntil(lambda: dialog.analysis is not None, timeout=10000)
    assert controller.audio_drive.layout.tracks[0].pregap_start == -150
    assert controller.audio_drive.layout.toc_hash == toc
    assert controller.disc.title == "Unsaved title"
    assert not any(t.checked for t in controller.disc.tracks)
    assert dialog.table.topLevelItemCount() == 1
    assert dialog.play_button.isEnabled()
    button = dialog.copy_encoded if compressed else dialog.copy_wav
    assert button.isEnabled()
    button.click()
    qtbot.waitUntil(lambda: bool(copies))
    _, settings = copies[0]
    assert settings["output_mode"] == OutputMode.RANGE
    assert settings["selection"].start == -150 * 588
    assert settings["selection"].end == 300 * 588
    assert settings["compressed"] is compressed


def test_shutdown_after_acceptance_does_not_open_save_dialog(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENAUDIOCOPY_VIRTUAL_FAST", "1")
    window = MainWindow(settings=Preferences(tmp_path / "current.cfg"))
    qtbot.addWidget(window)
    window.show()
    controller = window.controller
    controller.load_virtual("quick", Scenario.GAP_AUDIO)
    controller.execute("hidden_audio")
    qtbot.waitUntil(
        lambda: isinstance(window.active_dialog, HiddenAudioDialog), timeout=10000
    )
    dialog = window.active_dialog
    assert isinstance(dialog, HiddenAudioDialog)
    qtbot.waitUntil(lambda: dialog.analysis is not None, timeout=10000)
    calls = []
    monkeypatch.setattr(
        "openaudiocopy.ui.workflows.range_extraction.QFileDialog.getSaveFileName",
        lambda *_args: calls.append(True),
    )
    dialog.copy_wav.click()
    window.close()
    qtbot.wait(50)
    assert not calls
