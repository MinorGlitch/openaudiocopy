"""Catalog discovery depends on checked audio tracks and their boundary neighbours."""

import random
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

import pytest
from PySide6.QtWidgets import QFileDialog
from pytestqt.qtbot import QtBot
from support.audio import read_wave
from support.encoding import decode
from support.oracles.processing import reference_fade
from support.scripted_drive import ScriptedBackend, full_toc
from support.windows import library_window

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import JobPhase, JobResult
from openaudiocopy.core.layout.discovery import LayoutDiscoveryResult, LayoutIssue
from openaudiocopy.core.planning.plan import ExtractionPlan
from openaudiocopy.devices.hardware import HardwareService
from openaudiocopy.devices.hardware.drive import HardwareDrive, HardwareSession
from openaudiocopy.ui.main_window import MainWindow
from openaudiocopy.ui.state import GapHandling
from openaudiocopy.ui.workflows.engine_extraction import EngineExtractionDialog
from openaudiocopy.ui.workflows.layout_discovery import LayoutDiscoveryDialog

DATA_START = 160
DISC_SECTORS = 162


@pytest.fixture
def catalog_source(
    qtbot: QtBot, tmp_path: Path
) -> Iterator[tuple[MainWindow, ScriptedBackend]]:
    # The data track lies more than two seconds after the second track begins,
    # so audio remains of that track when the data boundary is assumed.
    backend = ScriptedBackend()
    backend.raw = random.Random(93474).randbytes(DISC_SECTORS * 2352)
    backend.snapshot = replace(
        backend.snapshot,
        toc=full_toc(
            ((1, 0, False), (2, 3, False), (3, DATA_START, True)),
            lead_out=DISC_SECTORS,
        ),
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
    window = library_window(qtbot, tmp_path)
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
    catalog_source: tuple[MainWindow, ScriptedBackend],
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
    catalog_source: tuple[MainWindow, ScriptedBackend],
    compressed: bool,
    selected: int,
) -> None:
    window, backend = catalog_source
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
    # The progress window closes as soon as the run ends, so follow the engine.
    finished: list[JobResult] = []
    plans: list[ExtractionPlan] = []
    controller.engine.completed.connect(finished.append)
    controller.engine.prepared.connect(plans.append)
    controller.execute("catalog_compressed" if compressed else "catalog_wav")
    dialog = window.active_dialog
    assert isinstance(dialog, LayoutDiscoveryDialog)
    qtbot.waitUntil(lambda: bool(finished), timeout=15000)

    # The data pregap that stays open does not stop the second track. Its
    # audio ends at the assumed data boundary, 150 sectors before the data.
    assert stages == ["discover", "choose"]
    # The window gets the drive back once the run's result has been handled,
    # which on a slow machine comes a moment after the engine reports.
    qtbot.waitUntil(lambda: controller.audio_drive is not None)
    updated = controller.audio_drive
    assert updated is not None
    assert updated.layout.tracks[2].data_boundary_assumed == (selected == 2)
    if selected == 2:
        assert "data track 03" in window.profiles.notice.text()

    result = finished[0]
    assert result and result.phase == JobPhase.COMPLETED, result
    assert len(result.outputs) == 1
    assert result.outputs[0].track_numbers == (selected,)
    if selected == 2:
        (file,) = plans[-1].output.files
        (span,) = file.spans
        assert (span.source.start, span.source.end) == (
            3 * 588,
            (DATA_START - 150) * 588,
        )
        raw = backend.raw[span.source.start * 4 : span.source.end * 4]
        expected = reference_fade(raw, 88200, 88200)
        path = result.outputs[0].path
        assert (decode(path) if compressed else read_wave(path)) == expected
        assert any("data track 03" in warning for warning in result.warnings)
