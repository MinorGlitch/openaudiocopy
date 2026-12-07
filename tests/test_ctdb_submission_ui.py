"""CTDB submission in the virtual workspace: silent, reviewed, or switched off.

The workspace's closed transport keeps each submission; nothing reaches CTDB.
"""

from pathlib import Path

import pytest
from PySide6.QtWidgets import QCheckBox
from pytestqt.qtbot import QtBot

from openaudiocopy.core.jobs.model import JobPhase, JobResult
from openaudiocopy.core.verification.ctdb.submission import SubmissionState
from openaudiocopy.demo.services import DemoTransport
from openaudiocopy.external.ctdb.submission import SUBMIT_URL
from openaudiocopy.outputs.logfile import read_report
from openaudiocopy.preferences import Preferences
from openaudiocopy.ui.main_window import MainWindow
from openaudiocopy.ui.settings import SettingsDialog
from openaudiocopy.ui.workflows.ctdb_submission import CTDBSubmissionDialog


@pytest.fixture
def window(qtbot: QtBot, tmp_path: Path) -> MainWindow:
    settings = Preferences(tmp_path / "current.cfg")
    window = MainWindow(settings=settings, library_path=tmp_path / "library.sqlite3")
    qtbot.addWidget(window)
    window.controller.load_virtual("quick")
    insertion = window.controller.insertion
    insertion.dismiss()
    qtbot.waitUntil(lambda: not insertion.runner.busy)
    window.show()
    return window


def ctdb_submissions(window: MainWindow) -> list:
    transport = window.controller.resources.transport
    assert isinstance(transport, DemoTransport)
    return [request for request in transport.submissions if request.url == SUBMIT_URL]


def rip(qtbot: QtBot, window: MainWindow, destination: Path) -> JobResult:
    dialog = window.controller.start_extraction(destination)
    dialog.start()
    qtbot.waitUntil(lambda: dialog.job_result is not None, timeout=60000)
    result = dialog.job_result
    assert result is not None
    assert result.phase == JobPhase.COMPLETED, result.failure
    return result


def test_a_virtual_rip_submits_into_the_closed_transport(
    qtbot: QtBot, window: MainWindow, tmp_path: Path
) -> None:
    window.controller.settings.update({"verification/ctdb_submit": True})

    result = rip(qtbot, window, tmp_path)

    assert ctdb_submissions(window)
    assert result.ctdb_submission is not None
    assert result.ctdb_submission.state == SubmissionState.SENT
    assert result.log_path is not None
    assert "Submit result: " in read_report(result.log_path)


def test_the_review_shows_the_fields_and_dont_send_sends_nothing(
    qtbot: QtBot, window: MainWindow, tmp_path: Path
) -> None:
    window.controller.settings.update(
        {
            "verification/ctdb_submit": True,
            "verification/ctdb_submit_review": True,
        }
    )
    review = window.controller.ctdb_submission_review

    dialog = window.controller.start_extraction(tmp_path)
    dialog.start()
    qtbot.waitUntil(lambda: review.dialog is not None, timeout=60000)
    shown = review.dialog
    assert isinstance(shown, CTDBSubmissionDialog)
    fields = shown.fields
    items = [fields.topLevelItem(index) for index in range(fields.topLevelItemCount())]
    names = {item.text(0) for item in items if item is not None}
    assert {"toc", "crc32", "trackcrcs", "userid", "drivename"} <= names
    shown.dont_send.click()
    qtbot.waitUntil(lambda: dialog.job_result is not None, timeout=60000)

    result = dialog.job_result
    assert result is not None and result.phase == JobPhase.COMPLETED
    assert result.ctdb_submission is not None
    assert result.ctdb_submission.state == SubmissionState.DECLINED
    assert ctdb_submissions(window) == []


def test_by_default_nothing_is_offered(
    qtbot: QtBot, window: MainWindow, tmp_path: Path
) -> None:
    # Submission stays off by default while OpenAudioCopy is in beta.
    result = rip(qtbot, window, tmp_path)

    assert result.ctdb_submission is None
    assert ctdb_submissions(window) == []


def test_oac_options_offer_both_choices(qtbot: QtBot, tmp_path: Path) -> None:
    dialog = SettingsDialog("eac", settings=Preferences(tmp_path / "current.cfg"))
    qtbot.addWidget(dialog)
    boxes = {box.text(): box for box in dialog.findChildren(QCheckBox)}
    submit = boxes["Submit whole-disc rips to CUETools DB"]
    review = boxes["Show what will be sent before sending"]

    assert not submit.isChecked() and not review.isChecked()
    assert not review.isEnabled()
    submit.setChecked(True)
    assert review.isEnabled()
