"""Independent normalization integration checks across repair and saved evidence."""

import json
from functools import partial
from pathlib import Path

import pytest
import test_ctdb_repair_integration as repair_fixture
from core.test_catalog_extraction import reference_fade
from core.test_normalization import reference_normalize
from core.test_selected_extraction import read_wave
from encoding.helpers import decode
from fixtures.ctdb.repair.helpers import ORIGINAL
from pytestqt.qtbot import QtBot

from openaudiocopy.application.repair_apply import apply_repair
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.catalog import CatalogSettings
from openaudiocopy.core.models.encoding import OutputPreset
from openaudiocopy.core.models.normalization import NormalizationSettings
from openaudiocopy.core.models.output import OutputMode
from openaudiocopy.outputs.logfile import read_report


@pytest.mark.parametrize(
    "mode", [OutputMode.TRACKS, OutputMode.IMAGE, OutputMode.CATALOG]
)
@pytest.mark.parametrize("compressed", [False, True])
def test_normalized_original_extraction_repair_and_manifests(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    mode: OutputMode,
    compressed: bool,
) -> None:
    configured_plan = partial(
        repair_fixture.make_plan,
        normalization=NormalizationSettings(enabled=True),
    )
    monkeypatch.setattr(repair_fixture, "make_plan", configured_plan)
    proposal = repair_fixture.setup_repair(
        tmp_path,
        mode,
        catalog=CatalogSettings(0, 9999, 2, 2) if mode == OutputMode.CATALOG else None,
        encodings=(OutputPreset(),) if compressed else (),
    )
    original = proposal.context.original
    assert original.log_path is not None
    original_text = read_report(original.log_path)
    original_reads = tuple(track.passes for track in original.tracks)
    for read in original.file_passes:
        assert read.processing is not None
        assert read.source_digest is not None and read.digest is not None
        assert read.source_digest != read.digest
    outcome = apply_repair(proposal, CancellationToken())
    assert outcome.log_path is not None
    assert original_reads == tuple(track.passes for track in original.tracks)
    assert read_report(outcome.log_path).startswith(original_text)

    for output in outcome.outputs:
        file = next(
            file
            for file in proposal.context.plan.output.files
            if file.filename == output.source_filename
        )
        raw = b"".join(
            ORIGINAL[span.source.start * 4 : span.source.end * 4] for span in file.spans
        )
        fades = file.processing.fades
        expected = reference_normalize(
            raw,
            reference_fade(raw, fades.fade_in_frames, fades.fade_out_frames),
        )
        assert (
            decode(output.path) if compressed else read_wave(output.path)
        ) == expected
        assert output.processing is not None

    manifest = json.loads(
        (
            proposal.context.plan.output_directory
            / proposal.context.plan.manifest_filename
        ).read_text()
    )
    assert manifest["plan"]["normalization"]["enabled"] is True
    assert manifest["result"]["file_passes"][0]["processing"]["source_peak"] > 0
    assert all(
        output["processing"] is not None for output in manifest["repair"]["outputs"]
    )
    original_digest = original.tracks[0].passes[0].digest
    assert original_digest is not None
    assert (
        manifest["result"]["tracks"][0]["passes"][0]["digest"]["crc32"]
        == original_digest.crc32
    )


def test_normalized_range_dialog_keeps_source_crc_separate(
    qtbot: QtBot, tmp_path: Path
) -> None:
    from core.test_selected_extraction import indexed_drive, interval

    from openaudiocopy.core.jobs.runner import ExtractionJob
    from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
    from openaudiocopy.ui.engine_bridge import EngineBridge
    from openaudiocopy.ui.workflows.engine_extraction import EngineExtractionDialog

    drive = indexed_drive()
    plan = make_plan(
        drive.info,
        drive.layout,
        [1],
        {},
        tmp_path,
        ExtractionSettings(use_accuraterip=False),
        output_mode=OutputMode.RANGE,
        selection=interval(3, 4),
        normalization=NormalizationSettings(enabled=True),
    )
    result = ExtractionJob(plan, drive, CancellationToken()).run()
    (read,) = result.file_passes
    assert read.source_digest and read.digest and read.source_digest != read.digest
    bridge = EngineBridge()
    dialog = EngineExtractionDialog(plan, drive, bridge)
    qtbot.addWidget(dialog)
    try:
        dialog._completed(result)
        messages = [
            dialog.status.item(index).text() for index in range(dialog.status.count())
        ]
        assert any(read.source_digest.crc32 in message for message in messages), (
            messages
        )
        assert any(
            read.digest.crc32 in message and "Output" in message for message in messages
        )
    finally:
        bridge.encoders.close()
        bridge.deleteLater()


@pytest.mark.parametrize("mode", list(OutputMode))
def test_peak_grid_projects_source_measurement_without_replacing_excerpt_history(
    qtbot: QtBot, tmp_path: Path, mode: OutputMode
) -> None:
    from core.test_selected_extraction import interval
    from test_selected_extraction_ui import make_window

    from openaudiocopy.core.jobs.model import JobPhase
    from openaudiocopy.core.jobs.runner import ExtractionJob
    from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan

    window = make_window(qtbot, tmp_path)
    drive = window.controller.audio_drive
    assert drive is not None
    plan = make_plan(
        drive.info,
        drive.layout,
        [1, 2],
        {},
        tmp_path,
        ExtractionSettings(use_accuraterip=False),
        output_mode=mode,
        selection=interval(3, 4) if mode == OutputMode.RANGE else None,
        catalog=CatalogSettings() if mode == OutputMode.CATALOG else None,
        normalization=NormalizationSettings(enabled=True),
    )
    try:
        for track in window.controller.disc.tracks:
            track.peak = "12.3 %"
        result = ExtractionJob(plan, drive, CancellationToken()).run()
        assert result.phase == JobPhase.COMPLETED
        window.controller._extraction_completed(result)
        for read_track in result.tracks:
            shown = next(
                t
                for t in window.controller.disc.tracks
                if t.number == read_track.number
            )
            if mode in (OutputMode.RANGE, OutputMode.CATALOG):
                assert shown.peak == "12.3 %"
            else:
                peak = read_track.passes[-1].source_peak
                assert peak is not None
                tenths = peak * 1000 // 32767
                assert shown.peak == f"{tenths // 10}.{tenths % 10} %"
    finally:
        window.close()
        qtbot.waitUntil(lambda: not window.isVisible())


@pytest.mark.parametrize("mode", [OutputMode.TRACKS, OutputMode.IMAGE])
def test_normalization_log_settings_and_measurement_order(
    tmp_path: Path, mode: OutputMode
) -> None:
    from core.test_selected_extraction import indexed_drive

    from openaudiocopy.core.jobs.model import JobPhase
    from openaudiocopy.core.jobs.runner import ExtractionJob
    from openaudiocopy.core.models.audio import GapPolicy, MissingSamples
    from openaudiocopy.core.models.units import SampleFrameOffset
    from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
    from openaudiocopy.outputs.report import result_text

    drive = indexed_drive()
    plan = make_plan(
        drive.info,
        drive.layout,
        [1, 2],
        {},
        tmp_path,
        ExtractionSettings(
            use_accuraterip=False,
            gap_policy=GapPolicy.NEXT,
            read_offset_frames=SampleFrameOffset(-47),
            missing_samples=MissingSamples.PAD_SILENCE,
        ),
        output_mode=mode,
        normalization=NormalizationSettings(enabled=True),
    )
    result = ExtractionJob(plan, drive, CancellationToken()).run()
    assert result.phase == JobPhase.COMPLETED
    text = result_text(result)
    assert (
        text.index("Null samples used in CRC")
        < text.index("Normalize to")
        < text.index("Used interface")
    )
    assert (
        text.index("Unavailable audio was replaced with silence")
        < text.index("     Peak level ")
        < text.index("Copy CRC")
    )
