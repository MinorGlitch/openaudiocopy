"""Existing Normalize controls configure the ordinary extraction workflow."""

from functools import partial
from pathlib import Path

import pytest
import support.ctdb_repair as repair_fixture
from PySide6.QtWidgets import QFileDialog, QMessageBox, QSpinBox
from pytestqt.qtbot import QtBot
from support.audio import read_wave
from support.ctdb_repair import ORIGINAL
from support.encoding import decode
from support.extraction_jobs import run_extraction, saved_manifest
from support.indexed_disc import PCM
from support.oracles.processing import reference_fade, reference_normalize
from support.windows import make_window

from openaudiocopy.application.repair_apply import apply_repair
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import JobPhase
from openaudiocopy.core.models.catalog import CatalogSettings
from openaudiocopy.core.models.encoding import OutputPreset
from openaudiocopy.core.models.normalization import NormalizationSettings
from openaudiocopy.core.models.output import OutputMode
from openaudiocopy.outputs.logfile import read_report
from openaudiocopy.preferences import Preferences
from openaudiocopy.ui.settings import SettingsDialog
from openaudiocopy.ui.workflows.engine_extraction import EngineExtractionDialog


@pytest.mark.parametrize("compressed", [False, True])
def test_saved_normalization_settings_apply_to_extraction(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, compressed: bool
) -> None:
    window = make_window(qtbot, tmp_path)
    window.controller.settings.update({"normalization/enabled": True})
    monkeypatch.setattr(
        QFileDialog, "getExistingDirectory", lambda *args: str(tmp_path)
    )
    try:
        window.controller.execute("copy_compressed" if compressed else "copy_wav")
        dialog = window.active_dialog
        assert isinstance(dialog, EngineExtractionDialog)
        assert dialog.plan.normalization.enabled
        qtbot.waitUntil(lambda: dialog.job_result is not None, timeout=15000)
        result = dialog.job_result
        assert result and result.phase == JobPhase.COMPLETED, result
        for item, shown in zip(
            result.tracks, window.controller.disc.tracks, strict=True
        ):
            peak = item.passes[-1].source_peak
            assert peak is not None
            tenths = peak * 1000 // 32767
            assert shown.peak == f"{tenths // 10}.{tenths % 10} %"
        for file, output in zip(dialog.plan.output.files, result.outputs, strict=True):
            raw = b"".join(
                PCM[s.source.start * 4 : s.source.end * 4] for s in file.spans
            )
            assert (
                decode(output.path) if compressed else read_wave(output.path)
            ) == reference_normalize(raw)
    finally:
        window.close()
        qtbot.waitUntil(lambda: not window.isVisible())


def test_normalization_threshold_validation(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = Preferences(tmp_path / "current.cfg")
    dialog = SettingsDialog("eac", settings=settings)
    qtbot.addWidget(dialog)
    controls = dialog.pages["Normalize"].controls
    lower = controls["lower_threshold"]
    upper = controls["upper_threshold"]
    assert isinstance(lower, QSpinBox) and isinstance(upper, QSpinBox)
    lower.setValue(100)
    upper.setValue(50)
    messages = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: messages.append(args))
    dialog.accept()
    assert messages and settings.get("normalization/lower_threshold") == 85
    lower.setValue(30)
    dialog.accept()
    assert Preferences(settings.path).get("normalization/lower_threshold") == 30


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

    manifest = saved_manifest(proposal.context.plan)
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
    from support.indexed_disc import indexed_drive, interval

    from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
    from openaudiocopy.ui.engine_bridge import EngineBridge
    from openaudiocopy.ui.extraction_context import ExtractionContext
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
    result = run_extraction(plan, drive, CancellationToken())
    (read,) = result.file_passes
    assert read.source_digest and read.digest and read.source_digest != read.digest
    bridge = EngineBridge()
    dialog = EngineExtractionDialog(plan, ExtractionContext(drive=drive), bridge)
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
        bridge.cancel()
        qtbot.waitUntil(lambda: not bridge.busy)
        bridge.deleteLater()


@pytest.mark.parametrize("mode", list(OutputMode))
def test_peak_grid_projects_source_measurement_without_replacing_excerpt_history(
    qtbot: QtBot, tmp_path: Path, mode: OutputMode
) -> None:
    from support.indexed_disc import interval
    from support.windows import make_window

    from openaudiocopy.core.jobs.model import JobPhase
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
        result = run_extraction(plan, drive, CancellationToken())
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
    from support.indexed_disc import indexed_drive

    from openaudiocopy.core.jobs.model import JobPhase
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
    result = run_extraction(plan, drive, CancellationToken())
    assert result.phase == JobPhase.COMPLETED
    text = result_text(result)
    assert (
        text.index("Null samples used in CRC")
        < text.index("Normalize to")
        < text.index("Used interface")
    )
    # EAC's block has no line for padded audio; OpenAudioCopy's section has.
    assert (
        text.index("     Peak level ")
        < text.index("Copy CRC")
        < text.index("End of status report")
        < text.index("\n---- OpenAudioCopy\n")
        < text.index("Unavailable audio was replaced with silence")
    )
