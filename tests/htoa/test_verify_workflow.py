"""Independent first-pregap workflow regression probes."""

from dataclasses import replace
from pathlib import Path

import pytest
from core.test_selected_extraction import read_wave
from encoding.helpers import decode
from pytestqt.qtbot import QtBot

from openaudiocopy.application.hidden_audio import analyze_hidden_audio
from openaudiocopy.application.layout import discover_drive_layout
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import JobPhase
from openaudiocopy.core.jobs.runner import ExtractionJob
from openaudiocopy.core.models.encoding import OutputPreset
from openaudiocopy.core.models.output import OutputMode
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.demo.catalog import Scenario, album_by_key
from openaudiocopy.demo.workspace import open_workspace


@pytest.mark.parametrize("compressed", [False, True])
def test_first_gap_copy_does_not_require_the_next_audio_pregap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, compressed: bool
) -> None:
    monkeypatch.setenv("OPENAUDIOCOPY_VIRTUAL_FAST", "1")
    workspace = open_workspace(
        tmp_path / "workspace", album_by_key("quick"), Scenario.GAP_AUDIO
    )
    cancel = CancellationToken()
    layout = discover_drive_layout(workspace.drive, cancel).layout
    second = replace(
        layout.tracks[1],
        pregap_known=False,
        indices=tuple(i for i in layout.tracks[1].indices if i.number != 0),
    )
    layout = replace(layout, tracks=(layout.tracks[0], second, *layout.tracks[2:]))
    result = analyze_hidden_audio(workspace.drive.with_layout(layout), cancel)
    gap = result.analysis.gaps[0]
    assert gap.extent is not None
    assert gap.measurement is not None and gap.measurement.complete
    plan = make_plan(
        result.drive.info,
        result.drive.layout,
        [],
        {},
        tmp_path,
        ExtractionSettings(),
        output_mode=OutputMode.RANGE,
        selection=gap.extent,
        encodings=(OutputPreset(),) if compressed else (),
    )
    job = ExtractionJob(plan, result.drive, cancel).run()
    assert job.phase == JobPhase.COMPLETED, job.failure
    if compressed:
        actual = decode(job.outputs[0].path)
    else:
        actual = read_wave(job.outputs[0].path)
    assert actual == workspace.backend.source.read(gap.extent.start, gap.extent.frames)


def test_negative_hidden_audio_audition_uses_complete_selected_range(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from playback.test_playback import Output

    from openaudiocopy.preferences import Preferences
    from openaudiocopy.ui.main_window import MainWindow
    from openaudiocopy.ui.workflows.hidden_audio import HiddenAudioDialog

    monkeypatch.setenv("OPENAUDIOCOPY_VIRTUAL_FAST", "1")
    window = MainWindow(settings=Preferences(tmp_path / "current.cfg"))
    qtbot.addWidget(window)
    window.show()
    controller = window.controller
    controller.load_virtual("quick", Scenario.HTOA_NEGATIVE)
    outputs = []

    def factory() -> Output:
        output = Output()
        outputs.append(output)
        return output

    controller.playback.service._worker.factory = factory
    controller.execute("hidden_audio")
    qtbot.waitUntil(
        lambda: isinstance(window.active_dialog, HiddenAudioDialog), timeout=10000
    )
    dialog = window.active_dialog
    assert isinstance(dialog, HiddenAudioDialog)
    qtbot.waitUntil(lambda: dialog.analysis is not None, timeout=10000)
    assert dialog.play_button.isEnabled()
    assert dialog.analysis is not None
    gap = dialog.analysis.gaps[0]
    assert gap.extent is not None
    assert controller.virtual_workspace is not None
    expected = controller.virtual_workspace.backend.source.read(
        gap.extent.start, gap.extent.frames
    )
    dialog.play_button.click()
    qtbot.waitUntil(
        lambda: bool(outputs) and not controller.playback.service.busy, timeout=10000
    )
    assert outputs[0].pcm == expected
    dialog.reject()


def test_first_gap_measurement_does_not_need_a_later_data_pregap(
    tmp_path: Path,
) -> None:
    from core.test_gap_silence import gap_drive

    from openaudiocopy.core.models.disc import TrackKind
    from openaudiocopy.core.models.units import SectorAddress
    from openaudiocopy.devices.virtual import MemoryPcm, VirtualDrive

    original = gap_drive().layout
    first, second = original.tracks[:2]
    second = replace(second, kind=TrackKind.DATA, indices=(), pregap_known=False)
    layout = replace(
        original,
        tracks=(first, second),
        lead_out=SectorAddress(8),
        sessions=(),
    )
    result = analyze_hidden_audio(
        VirtualDrive(layout, MemoryPcm(bytes(8 * 2352))), CancellationToken()
    )
    measured = result.analysis.gaps[0].measurement
    assert measured is not None and measured.complete
    assert measured.observed_frames == 2 * 588

    gap = result.analysis.gaps[0]
    assert gap.extent is not None
    plan = make_plan(
        result.drive.info,
        result.drive.layout,
        [],
        {},
        tmp_path,
        ExtractionSettings(use_accuraterip=False),
        output_mode=OutputMode.RANGE,
        selection=gap.extent,
    )
    from openaudiocopy.core.jobs.model import JobPhase
    from openaudiocopy.core.jobs.runner import ExtractionJob

    job = ExtractionJob(plan, result.drive, CancellationToken()).run()
    assert job.phase == JobPhase.COMPLETED, job.failure
