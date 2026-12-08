"""First-pregap handling is visible without an automatic audio scan."""

from dataclasses import replace
from pathlib import Path

import pytest
from pytestqt.qtbot import QtBot
from support.virtual_disc import load_virtual

from openaudiocopy.application.gaps import GapAnalysis
from openaudiocopy.core.models.units import (
    SampleFrameOffset,
)
from openaudiocopy.demo.catalog import Scenario
from openaudiocopy.preferences import Preferences
from openaudiocopy.ui.main_window import MainWindow
from openaudiocopy.ui.state import GapHandling
from openaudiocopy.ui.workflows.hidden_audio import HiddenAudioDialog


@pytest.fixture
def window(qtbot: QtBot, tmp_path: Path) -> MainWindow:
    window = MainWindow(settings=Preferences(tmp_path / "current.cfg"))
    qtbot.addWidget(window)
    window.show()
    load_virtual(window.controller, "quick", Scenario.GAP_AUDIO)
    return window


def test_notice_uses_toc_without_reading_audio_and_tracks_selection(
    window: MainWindow, monkeypatch: pytest.MonkeyPatch
) -> None:
    controller = window.controller
    workspace = controller.virtual_workspace
    assert workspace is not None
    notice = window.hidden_audio
    assert notice.isVisible()
    assert "00:04.00" in notice.summary.text()
    assert "not checked" in notice.summary.text()
    assert "omitted" in notice.disposition.text()
    assert window.active_dialog is None
    assert not controller.engine.busy

    def no_scan(*_args: object, **_kwargs: object) -> None:
        pytest.fail("Showing first-pregap handling must not read the drive")

    monkeypatch.setattr(type(workspace.drive), "open", no_scan)
    controller.execute("gaps_next")
    assert "included after gap discovery" in notice.disposition.text()
    window.model.check_all(False)
    assert "track 1 is unchecked" in notice.disposition.text()
    window.model.check_all(True)
    controller.execute("gaps_leave")
    assert "omitted" in notice.disposition.text()


@pytest.mark.parametrize(
    ("scenario", "status"),
    [
        (Scenario.GAP_AUDIO, "Contains audio"),
        (Scenario.CLEAN, "Silent"),
        (Scenario.HTOA_UNREADABLE, "Inconclusive"),
    ],
)
def test_analysis_updates_notice_and_is_not_reused_for_another_disc(
    window: MainWindow, qtbot: QtBot, scenario: Scenario, status: str
) -> None:
    controller = window.controller
    load_virtual(controller, "quick", scenario)
    disc = controller.disc
    disc.title = "Unsaved album"
    window.model.check_all(False)
    window.hidden_audio.analyze.click()
    qtbot.waitUntil(lambda: isinstance(window.active_dialog, HiddenAudioDialog))
    dialog = window.active_dialog
    assert isinstance(dialog, HiddenAudioDialog)
    qtbot.waitUntil(lambda: dialog.analysis is not None, timeout=10000)
    analysis = dialog.analysis
    assert analysis is not None
    assert status in window.hidden_audio.summary.text()
    assert "unchecked" in window.hidden_audio.disposition.text()
    assert controller.gap_handling == GapHandling.PREVIOUS
    assert controller.disc.title == "Unsaved album"
    assert not any(track.checked for track in controller.disc.tracks)
    dialog.reject()
    qtbot.waitUntil(lambda: window.active_dialog is None)

    controller.clear_disc()
    assert window.hidden_audio.isHidden()
    load_virtual(controller, "quick", scenario)
    controller.hidden_audio.remember(disc, analysis)
    assert "not checked" in window.hidden_audio.summary.text()


def test_f3_measurement_updates_notice_and_boundary_change_clears_it(
    window: MainWindow, qtbot: QtBot
) -> None:
    controller = window.controller
    controller.execute("test_gaps")
    qtbot.waitUntil(
        lambda: "Contains audio" in window.hidden_audio.summary.text(), timeout=10000
    )
    assert window.active_dialog is not None
    window.active_dialog.reject()
    qtbot.waitUntil(lambda: window.active_dialog is None)
    drive = controller.audio_drive
    assert drive is not None and hasattr(drive, "with_layout")
    first = drive.layout.tracks[0]
    shortened = replace(
        first, indices=tuple(index for index in first.indices if index.number != 0)
    )
    layout = replace(drive.layout, tracks=(shortened, *drive.layout.tracks[1:]))
    controller.audio_drive = drive.with_layout(layout)
    controller._refresh_gaps(layout)
    assert window.hidden_audio.isHidden()


def test_late_or_mismatched_measurement_does_not_change_notice(
    window: MainWindow,
) -> None:
    controller = window.controller
    drive = controller.audio_drive
    assert drive is not None
    analysis = GapAnalysis(
        replace(drive.layout, media_id="another-insertion"),
        correction=SampleFrameOffset(0),
        gaps=(),
    )
    before = window.hidden_audio.summary.text()
    controller.hidden_audio.remember(controller.disc, analysis)
    assert window.hidden_audio.summary.text() == before


def test_notice_agrees_with_track_and_image_plans(
    window: MainWindow, qtbot: QtBot, tmp_path: Path
) -> None:
    controller = window.controller
    controller._detect_gaps(include_indices=True)
    # Wait for the result: the detection dialog may not have opened yet.
    qtbot.waitUntil(
        lambda: (
            controller.audio_drive is not None
            and controller.audio_drive.layout.gaps_known
            and window.active_dialog is None
        ),
        timeout=10000,
    )
    for command, expected_start in (
        ("gaps_previous", 300 * 588),
        ("gaps_leave", 300 * 588),
        ("gaps_next", 0),
    ):
        controller.execute(command)
        plan = controller._plan_output(tmp_path)
        first_span = plan.output.files[0].spans[0]
        assert first_span.source.start == expected_start
        expected_label = "included" if expected_start == 0 else "omitted"
        assert expected_label in window.hidden_audio.disposition.text()

    controller.execute("gaps_previous")
    image = controller._plan_output(tmp_path, image=True)
    assert image.output.files[0].spans[0].source.start == 0
