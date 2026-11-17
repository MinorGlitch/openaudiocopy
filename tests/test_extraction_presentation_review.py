"""Extraction presentation retains its operation context across queued UI work."""

import hashlib
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock

import pytest
import test_extraction_results_lifecycle as lifecycle
from PySide6.QtCore import QCoreApplication, QEvent
from pytestqt.qtbot import QtBot
from shiboken6 import isValid

from openaudiocopy.application.extraction_tasks.model import ExtractionTask, TaskStatus
from openaudiocopy.application.repair_cleanup import CleanupOutcome
from openaudiocopy.core.jobs.model import JobPhase, JobResult, TrackResult
from openaudiocopy.core.models.operation import ExtractionOperation
from openaudiocopy.core.models.units import SampleFramePosition, SampleRange
from openaudiocopy.core.planning.plan import ExtractionPlan, make_plan
from openaudiocopy.core.repair.model import RepairAudio
from openaudiocopy.ui.main_window import MainWindow
from openaudiocopy.ui.workflows.engine_extraction import (
    EngineExtractionDialog,
    EngineResultsDialog,
)

extraction_window = lifecycle.extraction_window


def _plan(window: MainWindow, destination: Path) -> ExtractionPlan:
    drive = window.controller.audio_drive
    assert drive is not None
    return make_plan(
        drive.info,
        drive.layout,
        [1],
        {},
        destination,
        operation=ExtractionOperation.TEST,
    )


def _result(plan: ExtractionPlan) -> JobResult:
    return JobResult(
        job_id=plan.job_id,
        phase=JobPhase.COMPLETED,
        virtual_source=True,
        operation=plan.operation,
        tracks=tuple(
            TrackResult(track.source.number, track.title) for track in plan.tracks
        ),
        directory=None,
    )


@pytest.mark.parametrize("route", ["fresh", "resume", "view"])
def test_result_routes_capture_services_before_deferred_presentation(
    qtbot: QtBot,
    extraction_window: MainWindow,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    route: str,
) -> None:
    window = extraction_window
    owner = window.controller
    workspace = owner.workspaces.current
    started = Mock()
    monkeypatch.setattr(owner.engine, "start", started)
    presented = Mock(wraps=EngineResultsDialog)
    monkeypatch.setattr(
        "openaudiocopy.ui.extraction_controller.EngineResultsDialog", presented
    )
    plan = _plan(window, tmp_path)
    result = _result(plan)
    task = ExtractionTask(
        plan, tmp_path, 0, 0, status=TaskStatus.HISTORY, result=result
    )

    if route == "view":
        owner.settings.update({"general/show_status": False})
        owner.extractions.show_result(task)
    else:
        if route == "fresh":
            dialog = owner.start_extraction(
                tmp_path, operation=ExtractionOperation.TEST
            )
            plan = dialog.plan
            result = _result(plan)
        else:
            owner.extractions.resume(task)
            dialog = window.active_dialog
        assert isinstance(dialog, EngineExtractionDialog)
        qtbot.waitUntil(lambda: started.called)
        owner.engine.completed.emit(result)
        dialog.accept()

    assert not presented.called
    replacement = owner.workspaces.select(tmp_path / "second-workspace")
    assert replacement is not workspace
    qtbot.waitUntil(lambda: presented.called)
    assert presented.call_count == 1
    arguments = presented.call_args.kwargs
    assert arguments["tasks"] is workspace.extractions
    assert arguments["encoders"] is workspace.encoders
    assert arguments["tasks"] is not replacement.extractions
    assert isinstance(window.active_dialog, EngineResultsDialog)
    assert window.active_dialog.isVisible()


def test_delayed_launch_cannot_start_after_workspace_switch(
    extraction_window: MainWindow,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner = extraction_window.controller
    started = Mock()
    monkeypatch.setattr(owner.engine, "start", started)
    dialog = owner.start_extraction(tmp_path, operation=ExtractionOperation.TEST)
    owner.workspaces.select(tmp_path / "second-workspace")
    QCoreApplication.processEvents()
    started.assert_not_called()
    assert not dialog.running
    assert "workspace operation" in dialog.status.item(0).text()
    dialog.reject()


def test_dismissed_launch_cannot_start_when_playback_later_releases(
    extraction_window: MainWindow,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner = extraction_window.controller
    started = Mock()
    callbacks: list[Callable[[], None]] = []

    def handoff(action: Callable[[], None]) -> bool:
        callbacks.append(action)
        return True

    monkeypatch.setattr(owner.engine, "start", started)
    monkeypatch.setattr(owner.playback, "handoff", handoff)
    dialog = owner.start_extraction(tmp_path, operation=ExtractionOperation.TEST)
    assert len(callbacks) == 1
    dialog.reject()
    QCoreApplication.sendPostedEvents(dialog, QEvent.Type.DeferredDelete)
    assert not isValid(dialog)
    callbacks[0]()
    started.assert_not_called()


def test_no_drive_resume_does_not_wait_for_playback_handoff(
    qtbot: QtBot,
    extraction_window: MainWindow,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    window = extraction_window
    owner = window.controller
    plan = _plan(window, tmp_path)
    task = ExtractionTask(plan, tmp_path, 0, 0, status=TaskStatus.HISTORY)
    monkeypatch.setattr(owner, "audio_drive", None)
    handoff = Mock(side_effect=AssertionError("No-drive Resume requested playback"))
    monkeypatch.setattr(owner.playback, "handoff", handoff)
    started = Mock()
    monkeypatch.setattr(owner.engine, "start", started)
    owner.extractions.resume(task)
    qtbot.waitUntil(lambda: started.called)
    handoff.assert_not_called()
    assert started.call_args.args[1].drive is None
    assert started.call_args.kwargs["resume_id"] == task.identifier
    dialog = window.active_dialog
    assert isinstance(dialog, EngineExtractionDialog)
    owner.engine.completed.emit(_result(plan))
    # Avoid creating another result window during fixture teardown.
    dialog.job_result = None
    dialog.reject()


def test_hidden_results_surface_failed_cleanup_and_preserve_source(
    qtbot: QtBot,
    extraction_window: MainWindow,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    window = extraction_window
    owner = window.controller
    plan = _plan(window, tmp_path)
    path = tmp_path / "repair.pcm"
    path.write_bytes(bytes(4))
    audio = RepairAudio(
        path,
        SampleRange(SampleFramePosition(0), SampleFramePosition(1)),
        hashlib.sha256(path.read_bytes()).hexdigest(),
    )
    result = replace(_result(plan), repair_audio=audio)
    cleanup = Mock(return_value=CleanupOutcome(result, "Cannot remove owned source"))
    monkeypatch.setattr(
        "openaudiocopy.ui.workflows.engine_extraction.discard_repair_source", cleanup
    )
    owner.extractions._present(
        result,
        plan,
        owner.extractions._context(plan, owner.audio_drive, None),
        automatic=True,
        show_status=False,
    )
    qtbot.waitUntil(
        lambda: (
            isinstance(window.active_dialog, EngineResultsDialog)
            and window.active_dialog.keep_button.isVisible()
        )
    )
    dialog = window.active_dialog
    assert isinstance(dialog, EngineResultsDialog)
    assert dialog.isVisible()
    assert "Cannot remove owned source" in dialog.status.text()
    assert path.read_bytes() == bytes(4)
    assert cleanup.call_count == 1
    dialog.keep_button.click()
