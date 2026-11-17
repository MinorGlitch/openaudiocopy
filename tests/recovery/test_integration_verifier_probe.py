"""Independent recovery publication and UI probes."""

import json
from pathlib import Path

import pytest
from core.test_secure_reader import LOW, drive
from pytestqt.qtbot import QtBot
from recovery.jobs import resume_job, start_job

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import JobPhase
from openaudiocopy.core.models.recovery import ReadMode, RecoveryQuality
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.core.repair.model import RepairAudio
from openaudiocopy.devices.virtual import FaultKind, ReadFault


def test_cancel_during_commit_finishes_publication_and_records_current_report(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from openaudiocopy.outputs.replacement import ReplacementJournal

    source = drive(tuple(ReadFault(i, FaultKind.CORRUPT) for i in range(1, 17, 2)))
    plan = make_plan(
        source.info,
        source.layout,
        [1],
        {},
        tmp_path,
        ExtractionSettings(read_mode=ReadMode.SECURE, secure=LOW),
    )
    previous = start_job(plan, source, CancellationToken())
    assert previous.phase == JobPhase.FAILED
    token = CancellationToken()
    original_finish = ReplacementJournal.finish
    first = True

    def cancel_during_commit(
        self: ReplacementJournal, identifier: str, cancel: CancellationToken
    ) -> None:
        nonlocal first
        if first:
            first = False
            token.cancel()
        original_finish(self, identifier, cancel)

    monkeypatch.setattr(ReplacementJournal, "finish", cancel_during_commit)
    outcome = resume_job(plan, drive(), RecoveryQuality.MEDIUM, token, lambda _: None)
    saved = json.loads((plan.output_directory / plan.manifest_filename).read_text())
    assert outcome.result.phase == JobPhase.COMPLETED
    assert all(output.path.exists() for output in outcome.result.outputs)
    assert (
        saved["result"]["tracks"][0]["passes"][0]["read_commands"]
        == outcome.result.tracks[0].passes[0].read_commands
    )


def test_repair_cleanup_warning_keeps_source_owned_by_results_window(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from test_ctdb_repair_integration import setup_repair

    import openaudiocopy.application.repair_apply as repair_apply
    from openaudiocopy.ui.workflows.engine_extraction import EngineResultsDialog

    proposal = setup_repair(tmp_path)
    source = proposal.context.source.path
    original_discard = repair_apply.discard_repair_audio

    def busy_file(audio: RepairAudio) -> None:
        raise OSError("temporary sharing violation")

    monkeypatch.setattr(repair_apply, "discard_repair_audio", busy_file)
    outcome = repair_apply.apply_repair(proposal, CancellationToken())
    assert source.exists() and outcome.warnings
    assert outcome.retained_audio == proposal.context.source
    monkeypatch.setattr(repair_apply, "discard_repair_audio", original_discard)
    dialog = EngineResultsDialog(proposal.context.original, plan=proposal.context.plan)
    qtbot.addWidget(dialog)
    dialog.show()
    dialog._repair_completed(outcome)
    dialog.accept()
    qtbot.waitUntil(lambda: not dialog.busy)
    assert not source.exists()
