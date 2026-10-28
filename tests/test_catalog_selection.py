"""Catalog discovery depends on checked audio tracks and their boundary neighbours."""

from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

import pytest
from core.test_catalog_extraction import reference_fade
from core.test_selected_extraction import read_wave
from encoding.helpers import decode
from hardware.fakes import FakeBackend, full_toc
from PySide6.QtWidgets import QFileDialog
from pytestqt.qtbot import QtBot
from test_layout_workflow import _window

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import JobPhase
from openaudiocopy.core.layout.discovery import LayoutDiscoveryResult, LayoutIssue
from openaudiocopy.devices.hardware import HardwareService
from openaudiocopy.devices.hardware.drive import HardwareDrive, HardwareSession
from openaudiocopy.ui.main_window import MainWindow
from openaudiocopy.ui.state import GapHandling
from openaudiocopy.ui.workflows.engine_extraction import EngineExtractionDialog
from openaudiocopy.ui.workflows.layout_discovery import LayoutDiscoveryDialog


@pytest.fixture
def catalog_source(
    qtbot: QtBot, tmp_path: Path
) -> Iterator[tuple[MainWindow, FakeBackend]]:
    backend = FakeBackend()
    backend.snapshot = replace(
        backend.snapshot,
        toc=full_toc(((1, 0, False), (2, 3, False), (3, 6, True))),
    )
    drive = HardwareService(backend).load(backend.info.identifier, CancellationToken())
    drive = drive.with_layout(
        replace(
            drive.layout,
            tracks=tuple(
                replace(t, pregap_known=t.number != 3) for t in drive.layout.tracks
            ),
        )
    )
    window = _window(qtbot, tmp_path)
    window.controller.settings.update(
        {
            "drive/extraction/mode": "burst",
            "drive/offset/accuraterip": False,
            "verification/ctdb": False,
            "verification/online": False,
            "general/show_status": False,
        }
    )
    window.controller.load_drive(drive)
    window.show()
    try:
        yield window, backend
    finally:
        window.close()
        qtbot.waitUntil(lambda: not window.isVisible())


@pytest.mark.parametrize("compressed", [False, True])
@pytest.mark.parametrize("policy", list(GapHandling))
def test_unselected_audio_data_boundary_does_not_start_discovery(
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    catalog_source: tuple[MainWindow, FakeBackend],
    compressed: bool,
    policy: GapHandling,
) -> None:
    window, backend = catalog_source
    controller = window.controller
    controller.gap_handling = policy
    for track in controller.disc.tracks:
        track.checked = track.number == 1
    discoveries = []
    monkeypatch.setattr(controller, "_detect_gaps", lambda **kw: discoveries.append(kw))
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *_: str(tmp_path))

    controller.execute("catalog_compressed" if compressed else "catalog_wav")
    assert not discoveries
    progress = window.active_dialog
    assert isinstance(progress, EngineExtractionDialog)
    qtbot.waitUntil(lambda: progress.job_result is not None, timeout=15000)
    result = progress.job_result
    assert result and result.phase == JobPhase.COMPLETED, result
    assert len(result.outputs) == 1 and result.outputs[0].track_numbers == (1,)
    expected = reference_fade(backend.raw[: 3 * 2352], 88200, 88200)
    path = result.outputs[0].path
    assert (decode(path) if compressed else read_wave(path)) == expected


@pytest.mark.parametrize("compressed", [False, True])
@pytest.mark.parametrize("selected", [1, 2])
def test_discovery_continuation_retains_the_selected_track_scope(
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    catalog_source: tuple[MainWindow, FakeBackend],
    compressed: bool,
    selected: int,
) -> None:
    window, _backend = catalog_source
    controller = window.controller
    drive = controller.audio_drive
    assert isinstance(drive, HardwareDrive)
    first, second, data = drive.layout.tracks
    controller.load_drive(
        drive.with_layout(
            replace(
                drive.layout,
                tracks=(replace(first, pregap_known=False), second, data),
            )
        )
    )
    controller.gap_handling = GapHandling.NEXT
    for track in controller.disc.tracks:
        track.checked = track.number == selected
    stages: list[str] = []

    def discover(
        session: HardwareSession, cancel: CancellationToken, **_kwargs: object
    ) -> LayoutDiscoveryResult:
        session.check_media(cancel)
        stages.append("discover")
        first, second, data = session.layout.tracks
        return LayoutDiscoveryResult(
            layout=replace(
                session.layout, tracks=(replace(first, pregap_known=True), second, data)
            ),
            issues=(LayoutIssue(3, "Data pregap is still unknown"),),
        )

    def choose(*_args: object) -> str:
        stages.append("choose")
        return str(tmp_path)

    monkeypatch.setattr("openaudiocopy.application.layout.detect_layout", discover)
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", choose)
    controller.execute("catalog_compressed" if compressed else "catalog_wav")
    dialog = window.active_dialog
    assert isinstance(dialog, LayoutDiscoveryDialog)
    qtbot.waitUntil(lambda: window.active_dialog is not dialog)
    qtbot.wait(30)

    if selected == 2:
        assert stages == ["discover"]
        assert not controller.engine.busy
        assert "incomplete" in window.profiles.notice.text().lower()
        return

    assert stages == ["discover", "choose"]
    progress = window.active_dialog
    assert isinstance(progress, EngineExtractionDialog)
    qtbot.waitUntil(lambda: progress.job_result is not None, timeout=15000)
    result = progress.job_result
    assert result and result.phase == JobPhase.COMPLETED, result
    assert len(result.outputs) == 1 and result.outputs[0].track_numbers == (1,)
