"""Repair review, replacement and temporary source ownership in the real dialog."""

from pathlib import Path

from external.test_accuraterip_provider import Transport
from fixtures.ctdb.repair.helpers import RECOVERY
from pytestqt.qtbot import QtBot
from test_ctdb_repair_integration import setup_repair

from openaudiocopy.external.cache import ResponseCache
from openaudiocopy.external.ctdb.provider import CTDBProvider
from openaudiocopy.external.http import Response
from openaudiocopy.external.resources import FetchMode, ResourceClient
from openaudiocopy.outputs.logfile import read_report
from openaudiocopy.ui.workflows.engine_extraction import EngineResultsDialog


def test_review_apply_and_saved_log_keep_repair_results(
    qtbot: QtBot, tmp_path: Path
) -> None:
    proposal = setup_repair(tmp_path)
    provider = CTDBProvider(
        ResourceClient(
            Transport(Response(200, RECOVERY)), ResponseCache(tmp_path / "cache.sqlite")
        )
    )
    dialog = EngineResultsDialog(
        proposal.context.original,
        plan=proposal.context.plan,
        provider=provider,
        mode=FetchMode.OFFLINE,
    )
    qtbot.addWidget(dialog)
    dialog.show()
    panel = dialog.repair_panel
    assert panel is not None
    assert not panel.isVisible()
    assert dialog.status.text() == "Track status and errors"
    assert dialog.save_button.text() == "Create Log"
    dialog.recovery_options.toggle.click()
    assert panel.isVisible()
    assert not panel.apply.isEnabled()
    panel.check.click()
    assert not dialog.recovery_options.toggle.isEnabled()
    qtbot.waitUntil(lambda: panel.proposal is not None, timeout=15000)
    assert panel.apply.isEnabled()
    assert dialog.recovery_options.toggle.isEnabled()
    assert proposal.context.source.path.exists()
    panel.apply.click()
    qtbot.waitUntil(lambda: panel.outcome is not None, timeout=15000)
    assert not panel.apply.isEnabled()
    saved = tmp_path / "saved.log"
    dialog.save_log(saved)
    assert "CTDB repair" in read_report(saved)
    assert not proposal.context.source.path.exists()
    dialog.accept()


def test_closing_results_discards_unrequested_repair_audio(
    qtbot: QtBot, tmp_path: Path
) -> None:
    proposal = setup_repair(tmp_path)
    result = proposal.context.original
    dialog = EngineResultsDialog(result)
    qtbot.addWidget(dialog)
    dialog.show()
    dialog.reject()
    qtbot.waitUntil(lambda: not dialog.busy)
    assert not proposal.context.source.path.exists()
    assert all(item.path.exists() for item in result.outputs)
