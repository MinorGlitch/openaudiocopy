"""Independent probe of repair-source cleanup through the results window."""

from pathlib import Path

import pytest
from pytestqt.qtbot import QtBot

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.repair.model import RepairAudio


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
