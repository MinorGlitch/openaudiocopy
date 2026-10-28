"""Independent catalog lifecycle and layout-discovery regression probes."""

from dataclasses import replace
from pathlib import Path

import pytest
from core.test_selected_extraction import indexed_drive
from playback.test_playback import Output
from PySide6.QtWidgets import QFileDialog, QMessageBox
from pytestqt.qtbot import QtBot
from test_selected_extraction_ui import make_window
from test_selected_ui_review import BlockingAudio

from openaudiocopy.core.jobs.model import JobPhase, PassStatus
from openaudiocopy.devices.virtual import VirtualDrive
from openaudiocopy.ui.state import GapHandling
from openaudiocopy.ui.workflows.engine_extraction import EngineExtractionDialog


def test_catalog_waits_for_playback_before_choosing_output(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    window = make_window(qtbot, tmp_path)
    audio = BlockingAudio()
    window.controller.load_drive(VirtualDrive(indexed_drive().layout, audio))
    window.controller.playback.service._worker.factory = Output
    choices = []

    def choose(*_args: object) -> str:
        assert not window.controller.playback.service.busy
        choices.append(True)
        return str(tmp_path)

    monkeypatch.setattr(QFileDialog, "getExistingDirectory", choose)
    try:
        window.controller.transport("play")
        qtbot.waitUntil(audio.entered.is_set)
        window.controller.execute("catalog_wav")
        qtbot.wait(30)
        assert not choices
        audio.released.set()
        qtbot.waitUntil(
            lambda: isinstance(window.active_dialog, EngineExtractionDialog)
        )
        dialog = window.active_dialog
        assert isinstance(dialog, EngineExtractionDialog)
        qtbot.waitUntil(lambda: dialog.job_result is not None)
        assert choices == [True]
        assert dialog.job_result and dialog.job_result.phase == JobPhase.COMPLETED
    finally:
        audio.released.set()
        window.close()
        qtbot.waitUntil(lambda: not window.isVisible())


def test_catalog_close_inside_folder_picker_starts_no_job(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    window = make_window(qtbot, tmp_path)

    def choose(*_args: object) -> str:
        window.close()
        return str(tmp_path)

    monkeypatch.setattr(QFileDialog, "getExistingDirectory", choose)
    window.controller.execute("catalog_wav")
    qtbot.waitUntil(lambda: not window.isVisible())
    assert not window.controller.engine.busy
    assert not list(tmp_path.rglob("*.wav"))


def test_catalog_skip_discards_only_current_file_and_finishes_next(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    window = make_window(qtbot, tmp_path)
    audio = BlockingAudio()
    window.controller.load_drive(VirtualDrive(indexed_drive().layout, audio))
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *_: str(tmp_path))
    monkeypatch.setattr(
        QMessageBox, "question", lambda *_: QMessageBox.StandardButton.Yes
    )
    try:
        window.controller.execute("catalog_wav")
        dialog = window.active_dialog
        assert isinstance(dialog, EngineExtractionDialog)
        qtbot.waitUntil(audio.entered.is_set)
        qtbot.waitUntil(dialog.skip_button.isEnabled)
        dialog.skip_track()
        audio.released.set()
        qtbot.waitUntil(lambda: dialog.job_result is not None)
        result = dialog.job_result
        assert result and result.phase == JobPhase.COMPLETED
        assert result.tracks[0].passes[0].status == PassStatus.SKIPPED
        assert len(result.outputs) == 1 and result.outputs[0].track_numbers == (2,)
        assert not list(tmp_path.rglob("01*.wav"))
        assert len(list(tmp_path.rglob("*.wav"))) == 1
    finally:
        audio.released.set()
        window.close()
        qtbot.waitUntil(lambda: not window.isVisible())


def test_catalog_discovers_needed_gaps_without_indices_or_cue(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    window = make_window(qtbot, tmp_path)
    original = indexed_drive()
    layout = replace(
        original.layout,
        tracks=tuple(
            replace(track, indices=(), pregap_known=False, indices_complete=False)
            for track in original.layout.tracks
        ),
    )
    window.controller.load_drive(VirtualDrive(layout, original._source))
    window.controller.gap_handling = GapHandling.NEXT
    window.controller.settings.update({"tools/create_cue": True})
    discoveries = []
    choices = []
    monkeypatch.setattr(
        window.controller,
        "_detect_gaps",
        lambda **kwargs: discoveries.append(kwargs),
    )
    monkeypatch.setattr(
        QFileDialog, "getExistingDirectory", lambda *_: choices.append(True) or ""
    )
    try:
        window.controller.execute("catalog_wav")
        assert len(discoveries) == 1 and not choices
        assert discoveries[0]["include_indices"] is False
        assert not window.controller.engine.busy
    finally:
        window.close()
        qtbot.waitUntil(lambda: not window.isVisible())


def test_catalog_default_policy_discovers_a_following_data_boundary(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from openaudiocopy.core.models.disc import DiscLayout, DiscTrack, TrackKind
    from openaudiocopy.core.models.units import SectorAddress
    from openaudiocopy.devices.virtual import MemoryPcm

    layout = DiscLayout(
        "catalog-mixed",
        (
            DiscTrack(1, SectorAddress(0), SectorAddress(20)),
            DiscTrack(
                2,
                SectorAddress(20),
                SectorAddress(30),
                kind=TrackKind.DATA,
                pregap_known=False,
            ),
        ),
        SectorAddress(30),
    )
    window = make_window(qtbot, tmp_path)
    controller = window.controller
    controller.load_drive(VirtualDrive(layout, MemoryPcm(bytes(30 * 2352))))
    assert controller.gap_handling == GapHandling.PREVIOUS
    messages = []
    discoveries = []
    monkeypatch.setattr(controller, "_message", lambda *args: messages.append(args))
    monkeypatch.setattr(
        controller, "_detect_gaps", lambda **kwargs: discoveries.append(kwargs)
    )
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *_: str(tmp_path))
    try:
        controller.execute("catalog_wav")
        assert not messages, messages
        assert len(discoveries) == 1
        assert discoveries[0]["include_indices"] is False
        assert not controller.engine.busy
    finally:
        window.close()
        qtbot.waitUntil(lambda: not window.isVisible())


def test_catalog_shutdown_cancels_blocked_read_without_publishing_audio(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    window = make_window(qtbot, tmp_path)
    audio = BlockingAudio()
    window.controller.load_drive(VirtualDrive(indexed_drive().layout, audio))
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *_: str(tmp_path))
    try:
        window.controller.execute("catalog_wav")
        dialog = window.active_dialog
        assert isinstance(dialog, EngineExtractionDialog)
        qtbot.waitUntil(audio.entered.is_set)
        window.close()
        assert window.closing
        audio.released.set()
        qtbot.waitUntil(lambda: not window.isVisible())
        assert not window.controller.engine.busy
        assert dialog.job_result and dialog.job_result.phase == JobPhase.CANCELLED
        assert not list(tmp_path.rglob("*.wav"))
    finally:
        audio.released.set()
        window.close()
        qtbot.waitUntil(lambda: not window.isVisible())


@pytest.mark.parametrize("later_data_session", [False, True])
def test_catalog_previous_does_not_discover_unneeded_boundaries(
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    later_data_session: bool,
) -> None:
    from openaudiocopy.core.models.disc import (
        DiscLayout,
        DiscSession,
        DiscTrack,
        TrackKind,
    )
    from openaudiocopy.core.models.units import SectorAddress
    from openaudiocopy.devices.virtual import MemoryPcm

    if later_data_session:
        layout = DiscLayout(
            "catalog-extra",
            (
                DiscTrack(1, SectorAddress(0), SectorAddress(20)),
                DiscTrack(
                    2,
                    SectorAddress(11420),
                    SectorAddress(11430),
                    kind=TrackKind.DATA,
                    pregap_known=False,
                ),
            ),
            SectorAddress(11430),
            sessions=(
                DiscSession(1, 1, 1, SectorAddress(20)),
                DiscSession(2, 2, 2, SectorAddress(11430)),
            ),
        )
    else:
        original = indexed_drive().layout
        layout = replace(
            original,
            tracks=tuple(
                replace(track, indices=(), pregap_known=False, indices_complete=False)
                for track in original.tracks
            ),
        )
    window = make_window(qtbot, tmp_path)
    controller = window.controller
    controller.load_drive(VirtualDrive(layout, MemoryPcm(bytes(30 * 2352))))
    assert controller.gap_handling == GapHandling.PREVIOUS
    discoveries = []
    choices = []
    monkeypatch.setattr(
        controller, "_detect_gaps", lambda **kwargs: discoveries.append(kwargs)
    )
    monkeypatch.setattr(
        QFileDialog, "getExistingDirectory", lambda *_: choices.append(True) or ""
    )
    try:
        controller.execute("catalog_wav")
        assert not discoveries
        assert choices == [True]
        assert not controller.engine.busy
    finally:
        window.close()
        qtbot.waitUntil(lambda: not window.isVisible())
