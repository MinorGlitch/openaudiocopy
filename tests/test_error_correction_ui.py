"""Real recovery events drive the lamps without flagging clean comparison reads."""

from dataclasses import dataclass, replace
from pathlib import Path
from types import SimpleNamespace

import pytest
from pytestqt.qtbot import QtBot

from openaudiocopy.core.jobs.model import JobPhase, JobProgress
from openaudiocopy.core.models.disc import DiscLayout, DiscTrack
from openaudiocopy.core.models.operation import ExtractionOperation
from openaudiocopy.core.models.recovery import (
    ReadMode,
    RecoveryPhase,
    RecoveryProgress,
    RecoveryQuality,
    RecoveryStatus,
    SecureSettings,
)
from openaudiocopy.core.models.units import (
    SampleFramePosition,
    SampleRange,
    SectorAddress,
)
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.devices.virtual import (
    FaultKind,
    GeneratedPcm,
    ReadFault,
    VirtualDrive,
)
from openaudiocopy.ui.engine_bridge import EngineBridge
from openaudiocopy.ui.workflows.engine_extraction import EngineExtractionDialog
from openaudiocopy.ui.workflows.error_correction import ErrorCorrectionIndicator


@dataclass(frozen=True)
class DisplayState:
    progress: RecoveryProgress
    lit_cells: int
    text: str
    height: int
    widget_heights: tuple[tuple[str, int], ...]


def run_dialog(
    qtbot: QtBot,
    directory: Path,
    *,
    operation: ExtractionOperation = ExtractionOperation.TEST,
    mode: ReadMode = ReadMode.SECURE,
    sectors: int = 1,
    faults: tuple[ReadFault, ...] = (),
    latency: float = 0,
    cancel: bool = False,
) -> tuple[EngineExtractionDialog, list[DisplayState]]:
    layout = DiscLayout(
        "indicator-fixture",
        (DiscTrack(1, SectorAddress(0), SectorAddress(sectors)),),
        SectorAddress(sectors),
    )
    drive = VirtualDrive(layout, GeneratedPcm(), faults=faults, read_latency=latency)
    plan = make_plan(
        drive.info,
        layout,
        [1],
        {},
        directory,
        ExtractionSettings(
            read_mode=mode,
            secure=SecureSettings(RecoveryQuality.HIGH),
            use_accuraterip=False,
            use_ctdb=False,
        ),
        operation=operation,
    )
    bridge = EngineBridge()
    dialog = EngineExtractionDialog(plan, drive, bridge)
    bridge.setParent(dialog)
    qtbot.addWidget(dialog)
    dialog.show()
    states: list[DisplayState] = []

    def capture(event: JobProgress) -> None:
        if event.recovery is None:
            return

        current_layout = dialog.layout()
        assert current_layout is not None
        states.append(
            DisplayState(
                event.recovery,
                dialog.error_correction.lit_cells,
                dialog.recovery_label.text(),
                current_layout.sizeHint().height(),
                tuple(
                    (name, widget.sizeHint().height())
                    for name, widget in (
                        ("track", dialog.track_label),
                        ("filename", dialog.filename),
                        ("track_progress", dialog.track_progress),
                        ("total_progress", dialog.total_progress),
                        ("recovery", dialog.recovery_label),
                        ("status", dialog.status),
                        ("cancel", dialog.cancel_button),
                        ("skip", dialog.skip_button),
                    )
                ),
            )
        )
        if cancel and event.recovery.phase == RecoveryPhase.REREADING:
            bridge.cancel()

    bridge.progress.connect(capture)
    dialog.start()
    try:
        qtbot.waitUntil(lambda: dialog.job_result is not None, timeout=5000)
    finally:
        bridge.cancel()
        qtbot.waitUntil(lambda: not bridge.busy)
        bridge.encoders.close()

    assert dialog.error_correction.lit_cells == 0
    assert dialog.recovery_label.text() == ""
    assert dialog.error_correction.isVisible() == (mode == ReadMode.SECURE)
    assert dialog.recovery_label.isVisible() == (mode == ReadMode.SECURE)
    return dialog, states


@pytest.mark.parametrize("operation", list(ExtractionOperation))
def test_clean_secure_reads_never_flash_or_move_the_status_layout(
    qtbot: QtBot, tmp_path: Path, operation: ExtractionOperation
) -> None:
    dialog, states = run_dialog(
        qtbot, tmp_path, operation=operation, sectors=12, latency=0.03
    )

    assert dialog.job_result is not None
    assert dialog.job_result.phase == JobPhase.COMPLETED
    assert dialog.job_result.tracks[0].recovery.status == RecoveryStatus.CONSISTENT
    assert any(s.progress.attempt == 2 for s in states)
    assert all(s.progress.phase == RecoveryPhase.CHECKING for s in states)
    assert all(s.lit_cells == 0 and s.text == "" for s in states)
    assert len({s.height for s in states}) == 1, {s.widget_heights for s in states}
    assert dialog.error_correction.completed_rows == 0


@pytest.mark.parametrize("operation", list(ExtractionOperation))
def test_burst_does_not_display_recovery(
    qtbot: QtBot, tmp_path: Path, operation: ExtractionOperation
) -> None:
    _, states = run_dialog(
        qtbot, tmp_path, operation=operation, mode=ReadMode.SEQUENTIAL
    )

    assert states == []


@pytest.mark.parametrize("resolved", [True, False])
@pytest.mark.parametrize(
    "operation", [ExtractionOperation.TEST, ExtractionOperation.COPY]
)
def test_fast_recovery_transitions_survive_progress_throttling(
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    resolved: bool,
    operation: ExtractionOperation,
) -> None:
    # No 50-ms interval elapses: only semantic transitions/round ends bypass
    # throttling. Qt still receives real events from the worker thread.
    monkeypatch.setattr(
        "openaudiocopy.core.jobs.runner.time", SimpleNamespace(monotonic=lambda: 0.0)
    )
    reads = (1,) if resolved else range(1, 65, 2)
    faults = tuple(ReadFault(i, FaultKind.CORRUPT, corrupt_frames=(7,)) for i in reads)
    dialog, states = run_dialog(qtbot, tmp_path, operation=operation, faults=faults)

    assert dialog.job_result is not None
    expected_phase = JobPhase.COMPLETED if resolved else JobPhase.FAILED
    assert dialog.job_result.phase == expected_phase
    active = [s for s in states if s.progress.phase == RecoveryPhase.REREADING]
    assert active and all(s.lit_cells > 0 and s.text for s in active)
    assert len({s.height for s in states}) == 1, {s.widget_heights for s in states}
    if resolved:
        cleared = [s for s in states if s.progress.phase == RecoveryPhase.RECOVERED]
        assert cleared and all(s.lit_cells == 0 and s.text == "" for s in cleared)
        assert dialog.error_correction.completed_rows == 1
    else:
        assert active[-1].progress.attempt == active[-1].lit_cells == 64
        assert dialog.error_correction.completed_rows == 4


def test_cancellation_clears_active_recovery_without_moving_layout(
    qtbot: QtBot, tmp_path: Path
) -> None:
    dialog, states = run_dialog(
        qtbot,
        tmp_path,
        faults=(ReadFault(1, FaultKind.CORRUPT, corrupt_frames=(7,)),),
        latency=0.03,
        cancel=True,
    )

    assert dialog.job_result is not None
    assert dialog.job_result.phase == JobPhase.CANCELLED
    assert any(s.lit_cells > 0 for s in states)
    assert len({s.height for s in states}) == 1, {s.widget_heights for s in states}


@pytest.mark.parametrize(
    ("quality", "rows"),
    [(RecoveryQuality.LOW, 1), (RecoveryQuality.MEDIUM, 2), (RecoveryQuality.HIGH, 4)],
)
def test_grid_uses_actual_rounds_and_preserves_dim_completed_rounds(
    qtbot: QtBot, quality: RecoveryQuality, rows: int
) -> None:
    indicator = ErrorCorrectionIndicator(quality=quality)
    qtbot.addWidget(indicator)
    indicator.show()
    assert indicator.rows == rows
    idle_color = indicator.grab().toImage().pixelColor(3, 3)
    progress = RecoveryProgress(
        source=SampleRange(SampleFramePosition(0), SampleFramePosition(588)),
        attempt=1,
        limit=quality.attempts,
        total_attempts=1,
        unresolved_frames=1,
        phase=RecoveryPhase.REREADING,
    )

    for attempt in range(1, quality.attempts + 1):
        indicator.set_recovery(replace(progress, attempt=attempt))
        assert indicator.lit_cells == attempt
        assert indicator.completed_rows == attempt // 16

    active_color = indicator.grab().toImage().pixelColor(3, 3)
    indicator.set_recovery(
        replace(
            progress,
            attempt=quality.attempts,
            phase=RecoveryPhase.RECOVERED,
            unresolved_frames=0,
        )
    )
    history_color = indicator.grab().toImage().pixelColor(3, 3)
    assert len({idle_color.name(), active_color.name(), history_color.name()}) == 3
    assert indicator.lit_cells == 0 and indicator.completed_rows == rows

    indicator.set_recovery(None)
    assert indicator.lit_cells == 0 and indicator.completed_rows == rows
    assert indicator.grab().toImage().pixelColor(3, 3) == history_color
