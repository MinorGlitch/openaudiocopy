"""The metadata provider choice does not control audio verification."""

from dataclasses import replace
from pathlib import Path

import pytest
from pytestqt.qtbot import QtBot
from support.ctdb import drive, response
from support.extraction_window import status_lines
from support.http import ScriptedTransport
from support.metadata_ui import window_for

from openaudiocopy.core.jobs.model import JobPhase
from openaudiocopy.core.models.operation import ExtractionOperation
from openaudiocopy.core.models.verification import VerificationStatus
from openaudiocopy.external.ctdb.provider import CTDBProvider
from openaudiocopy.external.http import Response
from openaudiocopy.external.resources import FetchMode
from openaudiocopy.outputs.logfile import read_report
from openaudiocopy.ui.workflows.engine_extraction import EngineResultsDialog


def test_online_ctdb_runs_from_extraction_and_exports_same_log(
    qtbot: QtBot, tmp_path: Path
) -> None:
    window, _ = window_for(qtbot, tmp_path)
    controller = window.controller
    controller.load_drive(drive())
    controller.select_metadata_provider("local")
    controller.settings.update({"drive/offset/accuraterip": False})
    transport = ScriptedTransport(Response(200, response()))
    controller.resources.transport = transport
    controller.ctdb = CTDBProvider(controller.resources)
    dialog = controller.start_extraction(
        tmp_path, operation=ExtractionOperation.TEST_COPY
    )
    assert dialog.plan.settings.use_ctdb
    assert dialog.context.mode == FetchMode.OFFLINE
    # This test explicitly supplies a closed fake transport for online lookup.
    dialog.context = replace(dialog.context, mode=FetchMode.ONLINE)
    lines = status_lines(dialog)
    dialog.start()
    qtbot.waitUntil(lambda: dialog.job_result is not None, timeout=15000)
    result = dialog.job_result
    assert result and result.phase == JobPhase.COMPLETED
    assert all(r.status == VerificationStatus.VERIFIED for r in result.ctdb), (
        result.ctdb
    )
    # A virtual drive outside the virtual workspace never submits, so the
    # lookup is the only request; the closed workspace transport is tested
    # separately.
    (lookup,) = transport.requests
    assert lookup.method == "GET"
    assert result.ctdb_submission is None
    assert result.log_path is not None
    assert "Submit result:" not in read_report(result.log_path)
    assert any("CUETools DB" in line for line in lines)
    export = EngineResultsDialog(result, window)
    qtbot.addWidget(export)
    path = tmp_path / "export.log"
    export.save_log(path)
    assert result.log_path and path.read_bytes() == result.log_path.read_bytes()


def test_local_response_precedes_network_and_disabled_ctdb_does_not_read_it(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    window, _ = window_for(qtbot, tmp_path)
    controller = window.controller
    controller.load_drive(drive())
    controller.settings.update({"drive/offset/accuraterip": False})
    transport = ScriptedTransport(Response(503, b""))
    controller.resources.transport = transport
    controller.ctdb = CTDBProvider(controller.resources)
    path = tmp_path / "ctdb.xml"
    path.write_bytes(response())
    original = controller._plan_output
    plan = replace(original(tmp_path), ctdb_file=path)
    monkeypatch.setattr(controller, "_plan_output", lambda *_args, **_kwargs: plan)
    dialog = controller.start_extraction(tmp_path)
    dialog.context = replace(dialog.context, mode=FetchMode.ONLINE)
    dialog.start()
    qtbot.waitUntil(lambda: dialog.job_result is not None, timeout=15000)
    assert (
        dialog.job_result
        and dialog.job_result.ctdb[0].status == VerificationStatus.VERIFIED
    )
    assert not transport.requests

    controller.settings.update({"verification/ctdb": False})
    second = tmp_path / "second"
    second.mkdir()
    plan = replace(original(second), ctdb_file=tmp_path / "does-not-exist.xml")
    dialog = controller.start_extraction(second)
    dialog.start()
    qtbot.waitUntil(lambda: dialog.job_result is not None, timeout=15000)
    assert dialog.job_result and dialog.job_result.phase == JobPhase.COMPLETED
    assert dialog.job_result.ctdb[0].status == VerificationStatus.NOT_RUN
    assert not transport.requests
