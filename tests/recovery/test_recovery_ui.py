"""Recovery controls share catalog ownership and retain failed reads on close."""

from collections.abc import Callable
from pathlib import Path

import pytest
from core.test_secure_reader import LOW, drive
from pytestqt.qtbot import QtBot
from recovery.jobs import start_job

from openaudiocopy.application.extraction import extraction_service
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import JobPhase, JobResult
from openaudiocopy.core.models.recovery import ReadMode
from openaudiocopy.core.planning.plan import (
    ExtractionPlan,
    ExtractionSettings,
    make_plan,
)
from openaudiocopy.devices.virtual import FaultKind, ReadFault
from openaudiocopy.ui.workflows.engine_extraction import EngineResultsDialog


def failed(tmp_path: Path) -> tuple[ExtractionPlan, JobResult]:
    source = drive(tuple(ReadFault(i, FaultKind.CORRUPT) for i in range(1, 17, 2)))
    plan = make_plan(
        source.info,
        source.layout,
        [1],
        {},
        tmp_path,
        ExtractionSettings(read_mode=ReadMode.SECURE, secure=LOW),
    )
    return plan, start_job(plan, source, CancellationToken())


def test_successful_retry_cleans_saved_audio_and_close_preserves_outputs(
    qtbot: QtBot, tmp_path: Path
) -> None:
    plan, result = failed(tmp_path)
    assert result.saved_audio is not None
    path = result.saved_audio.path
    dialog = EngineResultsDialog(result, plan=plan, drive=drive())
    qtbot.addWidget(dialog)
    dialog.show()
    panel = dialog.recovery_panel
    assert panel is not None
    assert not panel.isVisible()
    dialog.recovery_options.toggle.click()
    assert panel.isVisible()
    assert panel.retry.text() == "Retry with Medium recovery"
    with qtbot.waitSignal(dialog.result_changed, timeout=10000):
        panel.retry.click()
    assert dialog.job_result.phase == JobPhase.COMPLETED
    assert not panel.retry.isVisible()
    outputs = dialog.job_result.outputs
    assert outputs and all(item.path.exists() for item in outputs)
    assert not path.exists()
    with qtbot.waitSignal(dialog.finished, timeout=10000):
        dialog.accept()
    assert not path.exists()
    assert all(item.path.exists() for item in outputs)


def test_closing_failed_result_retains_saved_audio_until_explicit_discard(
    qtbot: QtBot, tmp_path: Path
) -> None:
    plan, result = failed(tmp_path)
    assert result.saved_audio is not None
    path = result.saved_audio.path
    content = path.read_bytes()
    dialog = EngineResultsDialog(result, plan=plan, drive=drive())
    qtbot.addWidget(dialog)
    dialog.show()
    with qtbot.waitSignal(dialog.finished):
        dialog.reject()
    assert path.read_bytes() == content
    with extraction_service(plan) as tasks:
        assert tasks.store.load(plan.job_id).saved is not None
        tasks.discard(plan.job_id, CancellationToken())
    assert not path.exists()


def test_cancelled_drive_handoff_cannot_start_a_later_recovery_request(
    qtbot: QtBot, tmp_path: Path
) -> None:
    plan, result = failed(tmp_path)
    pending: list[Callable[[], None]] = []

    def handoff(begin: Callable[[], None]) -> bool:
        pending.append(begin)
        return True

    dialog = EngineResultsDialog(result, plan=plan, drive=drive(), handoff=handoff)
    qtbot.addWidget(dialog)
    dialog.show()
    panel = dialog.recovery_panel
    assert panel is not None

    panel.start_retry()
    assert panel.waiting and not dialog.busy
    panel.cancel_recovery()
    panel.start_database_recovery()
    assert len(pending) == 2
    pending[0]()
    assert panel.waiting and not panel.running and not dialog.busy

    with qtbot.waitSignal(dialog.finished):
        dialog.reject()
    assert not panel.waiting
    pending[1]()
    assert not panel.running and not dialog.busy
    assert dialog.job_result.saved_audio is not None
    assert dialog.job_result.saved_audio.path.exists()


def test_catalog_discard_refuses_changed_files_after_results_close(
    qtbot: QtBot, tmp_path: Path
) -> None:
    plan, result = failed(tmp_path)
    assert result.saved_audio is not None
    path = result.saved_audio.path
    path.write_bytes(b"changed")
    dialog = EngineResultsDialog(result, plan=plan, drive=drive())
    qtbot.addWidget(dialog)
    dialog.show()

    with qtbot.waitSignal(dialog.finished):
        dialog.reject()
    assert path.read_bytes() == b"changed"
    with extraction_service(plan) as tasks:
        with pytest.raises(ValueError, match="changed"):
            tasks.discard(plan.job_id, CancellationToken())
        assert tasks.store.load(plan.job_id).saved is not None
    assert path.read_bytes() == b"changed"
