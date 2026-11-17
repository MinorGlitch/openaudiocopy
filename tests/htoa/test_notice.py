"""First-pregap handling is visible without an automatic audio scan."""

from dataclasses import replace
from pathlib import Path
from threading import Event

import pytest
from core.test_selected_extraction import read_wave
from encoding.helpers import decode
from playback.test_playback import Output
from pytestqt.qtbot import QtBot

from openaudiocopy.application.gaps import GapAnalysis
from openaudiocopy.application.hidden_audio import (
    HiddenAudioDiscovery,
    discover_hidden_audio,
)
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import AudioDrive
from openaudiocopy.core.models.output import OutputMode
from openaudiocopy.core.models.units import (
    SampleFrameCount,
    SampleFrameOffset,
    SampleFramePosition,
)
from openaudiocopy.demo.catalog import Scenario
from openaudiocopy.preferences import Preferences
from openaudiocopy.ui.main_window import MainWindow
from openaudiocopy.ui.state import GapHandling
from openaudiocopy.ui.workflows.hidden_audio import HiddenAudioDialog
from openaudiocopy.ui.workflows.hidden_audio_discovery import HiddenAudioDiscoveryDialog


@pytest.fixture
def window(qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> MainWindow:
    monkeypatch.setenv("OPENAUDIOCOPY_VIRTUAL_FAST", "1")
    window = MainWindow(settings=Preferences(tmp_path / "current.cfg"))
    qtbot.addWidget(window)
    window.show()
    window.controller.load_virtual("quick", Scenario.GAP_AUDIO)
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
    controller.load_virtual("quick", scenario)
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
    controller.load_virtual("quick", scenario)
    controller.hidden_audio.remember(disc, analysis)
    assert "not checked" in window.hidden_audio.summary.text()


@pytest.mark.parametrize(
    ("scenario", "start"), [(Scenario.GAP_AUDIO, 0), (Scenario.HTOA_NEGATIVE, -150)]
)
@pytest.mark.parametrize("detect_first", [False, True])
def test_listen_discovers_only_the_required_boundary_and_uses_shared_playback(
    window: MainWindow,
    qtbot: QtBot,
    monkeypatch: pytest.MonkeyPatch,
    scenario: Scenario,
    start: int,
    detect_first: bool,
) -> None:
    controller = window.controller
    controller.load_virtual("quick", scenario)
    if detect_first:
        controller.execute("detect_gaps")
        qtbot.waitUntil(lambda: window.active_dialog is None, timeout=10000)
    outputs: list[Output] = []

    def factory() -> Output:
        output = Output()
        outputs.append(output)
        return output

    def no_analysis(*_args: object, **_kwargs: object) -> None:
        pytest.fail("Listening must not require a silence scan")

    monkeypatch.setattr(
        "openaudiocopy.ui.workflows.hidden_audio.analyze_hidden_audio", no_analysis
    )
    controller.playback.service._worker.factory = factory
    window.model.check_all(False)
    window.hidden_audio.listen.click()
    qtbot.waitUntil(
        lambda: bool(outputs) and not controller.playback.service.busy, timeout=10000
    )
    workspace = controller.virtual_workspace
    assert workspace is not None
    assert outputs[0].pcm == workspace.backend.source.read(
        SampleFramePosition(start * 588), SampleFrameCount((300 - start) * 588)
    )
    assert controller.gap_handling == GapHandling.PREVIOUS
    assert "Not checked" in window.hidden_audio.summary.text()


@pytest.mark.parametrize("compressed", [False, True])
@pytest.mark.parametrize("detect_first", [False, True])
def test_inline_copy_publishes_the_complete_extended_pregap(
    window: MainWindow,
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    compressed: bool,
    detect_first: bool,
) -> None:
    controller = window.controller
    controller.load_virtual("quick", Scenario.HTOA_NEGATIVE)
    if detect_first:
        controller.execute("detect_gaps")
        qtbot.waitUntil(lambda: window.active_dialog is None, timeout=10000)
    monkeypatch.setattr(
        "openaudiocopy.ui.workflows.range_extraction.QFileDialog.getSaveFileName",
        lambda *_args: (str(tmp_path / "Hidden"), ""),
    )
    action = (
        window.hidden_audio.copy_compressed
        if compressed
        else window.hidden_audio.copy_wav
    )
    with qtbot.waitSignal(controller.engine.completed, timeout=15000) as completion:
        action.trigger()
    assert completion.args is not None
    result = completion.args[0]
    assert result.failure is None
    assert len(result.outputs) == 1
    output = result.outputs[0]
    actual = decode(output.path) if compressed else read_wave(output.path)
    workspace = controller.virtual_workspace
    assert workspace is not None
    expected = workspace.backend.source.read(
        SampleFramePosition(-150 * 588), SampleFrameCount(450 * 588)
    )
    assert any(expected[: 88200 * 4])
    assert actual == expected
    assert controller.gap_handling == GapHandling.PREVIOUS


@pytest.mark.parametrize("compressed", [False, True])
def test_inline_copy_uses_range_pipeline_without_changing_track_policy(
    window: MainWindow,
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    compressed: bool,
) -> None:
    controller = window.controller
    copies = []
    monkeypatch.setattr(
        controller, "start_extraction", lambda *args, **kwargs: copies.append(kwargs)
    )
    monkeypatch.setattr(
        "openaudiocopy.ui.workflows.range_extraction.QFileDialog.getSaveFileName",
        lambda *_args: (str(tmp_path / "Hidden"), ""),
    )
    window.model.check_all(False)
    action = (
        window.hidden_audio.copy_compressed
        if compressed
        else window.hidden_audio.copy_wav
    )
    action.trigger()
    qtbot.waitUntil(lambda: bool(copies), timeout=10000)
    assert copies[0]["output_mode"] == OutputMode.RANGE
    assert copies[0]["selection"].start == 0
    assert copies[0]["selection"].end == 300 * 588
    assert copies[0]["compressed"] == compressed
    assert controller.gap_handling == GapHandling.PREVIOUS
    assert not any(track.checked for track in controller.disc.tracks)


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
    qtbot.waitUntil(lambda: window.active_dialog is None, timeout=10000)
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


def test_deferred_action_does_not_follow_a_replaced_disc(
    window: MainWindow, monkeypatch: pytest.MonkeyPatch
) -> None:
    controller = window.controller
    pending = []
    monkeypatch.setattr(
        controller.playback, "handoff", lambda action: pending.append(action) or True
    )
    window.hidden_audio.listen.click()
    assert len(pending) == 1
    # Simulate confirmed removal while playback is stopping.
    controller.media._clear("CD removed")
    pending[0]()
    assert window.active_dialog is None
    assert not controller.playback.service.busy
    assert window.hidden_audio.isHidden()


@pytest.mark.parametrize("interrupt", ["cancel", "remove", "close"])
@pytest.mark.parametrize("compressed", [None, False, True])
def test_interrupted_inline_discovery_never_starts_listening_or_copying(
    window: MainWindow,
    qtbot: QtBot,
    monkeypatch: pytest.MonkeyPatch,
    interrupt: str,
    compressed: bool | None,
) -> None:
    controller = window.controller
    entered = Event()
    release = Event()

    def discover(
        drive: AudioDrive, cancel: CancellationToken, **_kwargs: object
    ) -> HiddenAudioDiscovery:
        result = discover_hidden_audio(drive, cancel)
        entered.set()
        assert release.wait(5)
        # Simulate cancellation just after the final worker check. The UI must
        # still refuse to publish this result or continue to another action.
        return result

    monkeypatch.setattr(
        "openaudiocopy.ui.workflows.hidden_audio_discovery.discover_hidden_audio",
        discover,
    )
    copies = []
    playback = []
    monkeypatch.setattr(
        "openaudiocopy.ui.hidden_audio_controller.save_range",
        lambda *args, **kwargs: copies.append(True),
    )
    monkeypatch.setattr(
        controller.playback.service,
        "play",
        lambda *args, **kwargs: playback.append(True),
    )
    original = controller.audio_drive
    controller.hidden_audio.open_range(compressed=compressed)
    dialog = window.active_dialog
    assert isinstance(dialog, HiddenAudioDiscoveryDialog)
    try:
        qtbot.waitUntil(entered.is_set)
        if interrupt == "cancel":
            dialog.reject()
        elif interrupt == "remove":
            controller.media._clear("CD removed")
        else:
            window.close()
    finally:
        release.set()
    qtbot.waitUntil(lambda: window.active_dialog is None)
    qtbot.wait(20)
    assert not copies and not playback
    if interrupt == "cancel":
        assert controller.audio_drive is original


def test_shutdown_after_inline_discovery_does_not_start_the_action(
    window: MainWindow, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    copies = []
    monkeypatch.setattr(
        "openaudiocopy.ui.hidden_audio_controller.save_range",
        lambda *args, **kwargs: copies.append(True),
    )
    window.hidden_audio.copy_wav.trigger()
    dialog = window.active_dialog
    assert isinstance(dialog, HiddenAudioDiscoveryDialog)
    dialog.accepted.connect(window.close)
    qtbot.waitUntil(lambda: not window.isVisible())
    qtbot.wait(20)
    assert not copies


def test_inline_listen_waits_for_a_poll_started_after_discovery(
    window: MainWindow, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    controller = window.controller
    release = Event()
    played = []

    def poll(cancel: CancellationToken) -> None:
        assert release.wait(5)
        cancel.check()

    def play(*_args: object) -> None:
        assert not controller.media.runner.busy
        played.append(True)

    monkeypatch.setattr(controller.playback.service, "play", play)
    window.hidden_audio.listen.click()
    dialog = window.active_dialog
    assert isinstance(dialog, HiddenAudioDiscoveryDialog)
    dialog.accepted.connect(lambda: controller.media._start("poll", poll))
    try:
        qtbot.waitUntil(lambda: controller.media._pending is not None)
        assert not played
    finally:
        release.set()
    qtbot.waitUntil(lambda: bool(played))
    assert len(played) == 1
