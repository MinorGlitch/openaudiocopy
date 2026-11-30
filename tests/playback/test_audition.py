"""Suspicious positions must be mapped to the published file, including images."""

from dataclasses import replace
from pathlib import Path

import pytest
from core.test_selected_extraction import interval
from pytestqt.qtbot import QtBot

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.progress import ExtractionProgress
from openaudiocopy.core.jobs.runner import ExtractionJob
from openaudiocopy.core.models.audio import GapPolicy, MissingSamples
from openaudiocopy.core.models.catalog import CatalogSettings
from openaudiocopy.core.models.output import OutputMode
from openaudiocopy.core.models.recovery import RecoveryReport, RecoveryStatus
from openaudiocopy.core.models.units import SampleFrameOffset
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.devices.virtual import demonstration_drive
from openaudiocopy.playback.audition import saved_auditions
from openaudiocopy.ui.workflows.audition import AuditionDialog

from .test_playback import player, region


@pytest.mark.parametrize("mode", list(OutputMode))
def test_audition_maps_corrected_source_into_saved_track_or_image(
    tmp_path: Path, mode: OutputMode
) -> None:
    drive = demonstration_drive(read_latency=0)
    plan = make_plan(
        drive.info,
        drive.layout,
        [1, 2, 3],
        {},
        tmp_path,
        ExtractionSettings(
            read_offset_frames=SampleFrameOffset(47),
            use_accuraterip=False,
            gap_policy=GapPolicy.NEXT,
            missing_samples=MissingSamples.PAD_SILENCE,
        ),
        output_mode=mode,
        catalog=CatalogSettings(0, 9999, 0, 0) if mode == OutputMode.CATALOG else None,
        selection=interval(0, drive.layout.lead_out)
        if mode == OutputMode.RANGE
        else None,
    )
    result = ExtractionJob(
        plan, drive, CancellationToken(), ExtractionProgress(plan, lambda _event: None)
    ).run()
    assert result.failure is None
    damaged = region(441000 + 47 + 132300, 441000 + 47 + 132301)
    track = result.tracks[1]
    report = RecoveryReport(
        status=RecoveryStatus.SUSPICIOUS, suspicious_ranges=(damaged,)
    )
    track = replace(track, passes=(replace(track.passes[0], recovery=report),))
    result = replace(result, tracks=(result.tracks[0], track))
    auditions = saved_auditions(result, plan)
    assert len(auditions) == 1
    expected = 441000 if mode in (OutputMode.IMAGE, OutputMode.RANGE) else 0
    assert auditions[0].suspicious == (region(expected + 44100, expected + 220501),)
    assert auditions[0].path in {output.path for output in result.outputs}
    auditions[0].path.unlink()
    assert saved_auditions(result, plan) == ()


def test_audition_plays_selected_saved_interval_and_closes(
    qtbot: QtBot, tmp_path: Path
) -> None:
    from openaudiocopy.playback.audition import Audition

    from .test_sources import wave_file

    path = tmp_path / "saved.wav"
    expected = wave_file(path)
    choice = Audition(1, path, region(0, 10000), (region(500, 2000),))
    with player(qtbot) as (service, outputs):
        dialog = AuditionDialog((choice,), service, None)
        qtbot.addWidget(dialog)
        dialog.show()
        root = dialog.positions.topLevelItem(0)
        assert root is not None
        child = root.child(0)
        assert child is not None
        dialog.positions.setCurrentItem(child)
        dialog.play_button.click()
        qtbot.waitUntil(lambda: bool(outputs) and not service.busy)
        assert bytes(outputs[0].pcm) == expected[2000:8000]
        dialog.accept()
