"""Repair is a checked replacement, with immutable original read results."""

import json
import os
import wave
from dataclasses import replace
from pathlib import Path

import pytest
from pytestqt.qtbot import QtBot
from support.ctdb_repair import (
    ORIGINAL,
    RECOVERY,
    damage,
    drive,
    response,
    setup_repair,
)
from support.extraction_jobs import run_extraction
from support.http import ScriptedTransport
from support.indexed_disc import interval

from openaudiocopy.application.repair_apply import apply_repair
from openaudiocopy.application.repair_model import RepairProposal
from openaudiocopy.application.repair_prepare import assess_repair, prepare_repair
from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.jobs.model import JobPhase
from openaudiocopy.core.models.audio import GapPolicy, MissingSamples
from openaudiocopy.core.models.catalog import CatalogSettings
from openaudiocopy.core.models.disc import TrackIndex
from openaudiocopy.core.models.encoding import AudioTags, OutputPreset
from openaudiocopy.core.models.output import OutputMode
from openaudiocopy.core.models.units import SampleFrameOffset, SectorAddress
from openaudiocopy.core.models.verification import VerificationStatus
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.devices.virtual import MemoryPcm, VirtualDrive
from openaudiocopy.external.cache import ResponseCache
from openaudiocopy.external.ctdb.provider import CTDBProvider
from openaudiocopy.external.http import Response
from openaudiocopy.external.resources import FetchMode, ResourceClient
from openaudiocopy.outputs.logfile import read_report
from openaudiocopy.outputs.replacement import RollbackError
from openaudiocopy.ui.workflows.engine_extraction import EngineResultsDialog


@pytest.mark.parametrize("mode", list(OutputMode))
def test_repair_replaces_only_the_existing_output_set(
    tmp_path: Path, mode: OutputMode
) -> None:
    proposal = setup_repair(tmp_path, mode)
    result = proposal.context.original
    assert result.log_path is not None
    original_log = read_report(result.log_path)
    outcome = apply_repair(proposal, CancellationToken())
    assert {p.path for p in outcome.outputs} == {p.path for p in result.outputs}
    output = bytearray()
    for item in outcome.outputs:
        with wave.open(str(item.path)) as audio:
            output.extend(audio.readframes(audio.getnframes()))
    assert output == ORIGINAL
    assert outcome.log_path is not None
    assert read_report(outcome.log_path).startswith(original_log)
    assert "CTDB repair" in read_report(outcome.log_path)
    assert not proposal.context.source.path.exists()
    assert not tuple(proposal.context.plan.output_directory.glob(".repair*"))
    report = json.loads(outcome.report_path.read_text())
    assert len(report["repair"]["corrections"]) == 5
    assert result.tracks[0].digest is not None
    assert result.tracks[0].digest != outcome.outputs[0].digest


@pytest.mark.parametrize("stage", ["cancel", "changed-output", "changed-source"])
def test_failed_repair_preserves_original_outputs(tmp_path: Path, stage: str) -> None:
    proposal = setup_repair(tmp_path)
    cancel = CancellationToken()
    paths = [item.path for item in proposal.context.original.outputs]
    if stage == "changed-output":
        paths[0].write_bytes(b"Changed after review")
    elif stage == "changed-source":
        with proposal.context.source.path.open("r+b") as stream:
            stream.write(b"Changed source")
    else:
        cancel.cancel()
    before = [path.read_bytes() for path in paths]
    with pytest.raises((ValueError, JobCancelled)):
        apply_repair(proposal, cancel)
    assert [path.read_bytes() for path in paths] == before
    assert proposal.context.source.path.exists()
    assert not tuple(proposal.context.plan.output_directory.glob(".repair-stage-*"))


@pytest.mark.parametrize("mode", list(OutputMode))
def test_boundary_padding_retains_audio_for_a_complete_repair_window(
    tmp_path: Path,
    mode: OutputMode,
) -> None:
    source = drive()
    local = tmp_path / "ctdb.xml"
    local.write_bytes(response())
    plan = make_plan(
        source.info,
        source.layout,
        [1, 2],
        {},
        tmp_path,
        ExtractionSettings(
            read_offset_frames=SampleFrameOffset(-47),
            missing_samples=MissingSamples.PAD_SILENCE,
            use_accuraterip=False,
            use_ctdb=True,
            allow_ctdb_repair=True,
        ),
        ctdb_file=local,
        output_mode=mode,
        catalog=CatalogSettings(0, 9999, 0, 0) if mode == OutputMode.CATALOG else None,
        selection=interval(0, source.layout.lead_out)
        if mode == OutputMode.RANGE
        else None,
        create_cue=mode in (OutputMode.TRACKS, OutputMode.IMAGE),
    )
    token = CancellationToken()
    result = run_extraction(plan, source, token)
    assert result.phase == JobPhase.COMPLETED
    assert result.ctdb[0].status == VerificationStatus.INCOMPLETE
    assert result.repair_audio is not None and result.repair_audio.missing_ranges
    assert result.log_path is not None
    original_log = result.log_path.read_bytes()
    provider = CTDBProvider(
        ResourceClient(
            ScriptedTransport(Response(200, RECOVERY)),
            ResponseCache(tmp_path / "cache.sqlite"),
        )
    )
    context = prepare_repair(plan, result, provider, FetchMode.ONLINE, token)
    proposal = assess_repair(context, 42, provider, FetchMode.ONLINE, token)
    assert len(proposal.repair.corrections) == 5
    outcome = apply_repair(proposal, token)
    actual = bytearray()
    for output in outcome.outputs:
        with wave.open(str(output.path)) as stream:
            actual.extend(stream.readframes(stream.getnframes()))
    assert actual == bytes(47 * 4) + ORIGINAL[: -47 * 4]
    assert outcome.log_path is not None
    assert outcome.log_path.read_bytes().startswith(original_log)
    assert not result.repair_audio.path.exists()


def test_audio_without_any_complete_candidate_window_is_discarded(
    tmp_path: Path,
) -> None:
    source = drive()
    local = tmp_path / "ctdb.xml"
    local.write_bytes(response())
    plan = make_plan(
        source.info,
        source.layout,
        [1, 2],
        {},
        tmp_path,
        ExtractionSettings(
            read_offset_frames=SampleFrameOffset(-15000),
            missing_samples=MissingSamples.PAD_SILENCE,
            use_accuraterip=False,
            use_ctdb=True,
            allow_ctdb_repair=True,
        ),
        ctdb_file=local,
    )
    result = run_extraction(plan, source, CancellationToken())
    assert result.phase == JobPhase.COMPLETED
    assert result.ctdb[0].status == VerificationStatus.INCOMPLETE
    assert result.repair_audio is None
    assert not (plan.output_directory / ".repair").exists()


def provider_for(root: Path) -> CTDBProvider:
    return CTDBProvider(
        ResourceClient(
            ScriptedTransport(Response(200, RECOVERY)),
            ResponseCache(root / "cache.sqlite"),
        )
    )


def replaces_output(source: str | Path, destination: str | Path) -> bool:
    """Tell a move of the replacement step from one made while rendering."""
    backup = Path(destination).parent.name == "rollback"
    restored = Path(source).parent.name == "rollback"
    published = not any(
        part.startswith(".repair-stage-") for part in Path(destination).parts
    )
    return backup or restored or published


# A replaced file takes two moves: its original aside, the new file in.
@pytest.mark.parametrize("failure_at", [1, 2, 3, 4, 5])
def test_replacement_failure_rolls_back_audio_cues_and_log(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure_at: int
) -> None:
    proposal = setup_repair(tmp_path)
    directory = proposal.context.plan.output_directory
    before = {path: path.read_bytes() for path, _hash in proposal.context.file_hashes}
    original = os.rename
    calls = 0

    def failing(source: str | Path, destination: str | Path) -> None:
        nonlocal calls
        calls += replaces_output(source, destination)
        if calls == failure_at and replaces_output(source, destination):
            raise OSError("simulated replacement failure")
        original(source, destination)

    monkeypatch.setattr(os, "rename", failing)
    with pytest.raises(OSError, match="simulated replacement failure"):
        apply_repair(proposal, CancellationToken())
    assert all(path.read_bytes() == data for path, data in before.items())
    assert not (directory / "repair.json").exists()
    assert not tuple(directory.glob(".repair-stage-*"))
    assert proposal.context.source.path.exists()


def test_cancellation_after_first_replacement_rolls_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    proposal = setup_repair(tmp_path)
    before = {path: path.read_bytes() for path, _hash in proposal.context.file_hashes}
    original = os.rename
    cancel = CancellationToken()

    def cancelling(source: str | Path, destination: str | Path) -> None:
        original(source, destination)
        if replaces_output(source, destination):
            cancel.cancel()

    monkeypatch.setattr(os, "rename", cancelling)
    with pytest.raises(JobCancelled):
        apply_repair(proposal, cancel)
    assert all(path.read_bytes() == data for path, data in before.items())


def test_rollback_failure_preserves_the_originals(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    proposal = setup_repair(tmp_path)
    first = proposal.context.original.outputs[0].path
    before = first.read_bytes()
    original = os.rename
    calls = 0

    def failing(source: str | Path, destination: str | Path) -> None:
        nonlocal calls
        calls += replaces_output(source, destination)
        # The first original steps aside; from then on the volume fails.
        if calls > 1:
            raise OSError("simulated failing volume")
        original(source, destination)

    monkeypatch.setattr(os, "rename", failing)
    with pytest.raises(RollbackError):
        apply_repair(proposal, CancellationToken())
    roots = tuple(proposal.context.plan.output_directory.glob(".repair-stage-*"))
    assert len(roots) == 1
    assert (roots[0] / "rollback" / "0").read_bytes() == before


# Planning forces the NEXT gap policy for images, ranges and indices, so only
# track and catalog files are planned differently by each policy.
@pytest.mark.parametrize(
    ("gap", "mode"),
    [
        *((gap, OutputMode.TRACKS) for gap in GapPolicy),
        *((gap, OutputMode.CATALOG) for gap in GapPolicy),
        (GapPolicy.NEXT, OutputMode.IMAGE),
        (GapPolicy.NEXT, OutputMode.RANGE),
        (GapPolicy.NEXT, OutputMode.INDICES),
    ],
)
def test_flac_and_wave_repair_preserve_gap_spans_tags_and_cues(
    tmp_path: Path, gap: GapPolicy, mode: OutputMode
) -> None:
    from support.encoding import decode

    from openaudiocopy.encoding.metadata import read_metadata

    source = drive()
    second = replace(
        source.layout.tracks[1],
        indices=(TrackIndex(0, SectorAddress(18)),),
    )
    source = VirtualDrive(
        replace(source.layout, tracks=(source.layout.tracks[0], second)),
        MemoryPcm(damage()),
    )
    xml = tmp_path / "ctdb.xml"
    xml.write_bytes(response())
    plan = make_plan(
        source.info,
        source.layout,
        [1, 2],
        {1: "One", 2: "Two"},
        tmp_path,
        ExtractionSettings(
            use_accuraterip=False,
            use_ctdb=True,
            allow_ctdb_repair=True,
            gap_policy=gap,
        ),
        ctdb_file=xml,
        create_cue=mode in (OutputMode.TRACKS, OutputMode.IMAGE),
        output_mode=mode,
        catalog=CatalogSettings(0, 9999, 0, 0) if mode == OutputMode.CATALOG else None,
        selection=interval(0, source.layout.lead_out)
        if mode == OutputMode.RANGE
        else None,
        encodings=(OutputPreset(),),
        keep_wave=True,
        tags=AudioTags(values=(("COMMENT", "First"), ("COMMENT", "Second"))),
    )
    result = run_extraction(plan, source, CancellationToken())
    assert result.phase == JobPhase.COMPLETED, result.failure
    if mode == OutputMode.CATALOG and gap != GapPolicy.PREVIOUS:
        # Excerpts never read verification audio beyond their selected output spans.
        assert result.ctdb[0].status == VerificationStatus.INCOMPLETE
        assert result.repair_audio is None
        return
    provider = provider_for(tmp_path)
    context = prepare_repair(
        plan, result, provider, FetchMode.ONLINE, CancellationToken()
    )
    proposal = assess_repair(
        context, 42, provider, FetchMode.ONLINE, CancellationToken()
    )
    original_cues = {path: path.read_bytes() for path in result.cue_sheets}
    outcome = apply_repair(proposal, CancellationToken())
    assert original_cues == {path: path.read_bytes() for path in result.cue_sheets}
    for output in outcome.outputs:
        file = next(
            f for f in plan.output.files if f.filename == output.source_filename
        )
        expected = b"".join(
            ORIGINAL[span.source.start * 4 : span.source.end * 4] for span in file.spans
        )
        if output.path.suffix == ".wav":
            with wave.open(str(output.path)) as audio:
                actual = audio.readframes(audio.getnframes())
        else:
            actual = decode(output.path)
            assert [
                (k, v) for k, v in read_metadata(output.path).tags if k == "COMMENT"
            ] == [("COMMENT", "First"), ("COMMENT", "Second")]
        assert actual == expected
    assert not list(plan.output_directory.rglob("*.pcm"))


def test_ui_can_review_apply_and_export_repair_log(
    qtbot: QtBot, tmp_path: Path
) -> None:
    proposal = setup_repair(tmp_path)
    context = proposal.context
    dialog = EngineResultsDialog(
        context.original,
        plan=context.plan,
        provider=provider_for(tmp_path),
        mode=FetchMode.OFFLINE,
    )
    qtbot.addWidget(dialog)
    dialog.show()
    panel = dialog.repair_panel
    assert panel is not None
    panel.check_repair()
    qtbot.waitUntil(
        lambda: (
            panel.proposal is not None
            or (not dialog.busy and "available" not in panel.status.text())
        ),
        timeout=15000,
    )
    assert panel.proposal is not None, panel.status.text()
    assert panel.apply.isEnabled()
    panel.apply_repair()
    qtbot.waitUntil(lambda: not dialog.busy, timeout=15000)
    assert panel.outcome is not None, panel.status.text()
    assert panel.outcome.log_path is not None
    exported = tmp_path / "export.log"
    dialog.save_log(exported)
    assert exported.read_bytes() == panel.outcome.log_path.read_bytes()
    assert "CTDB repair" in dialog.report.toPlainText()
    dialog.accept()
    assert not context.source.path.exists()


def test_ui_close_during_repair_waits_and_keeps_originals(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import threading

    from openaudiocopy.ui.workflows import ctdb_repair

    proposal = setup_repair(tmp_path)
    context = proposal.context
    before = {path: path.read_bytes() for path, _hash in context.file_hashes}
    entered = threading.Event()

    def waiting(
        _proposal: RepairProposal,
        cancel: CancellationToken,
        _progress: object,
        *,
        queue: object = None,
    ) -> None:
        entered.set()
        while True:
            cancel.wait(0.01)

    monkeypatch.setattr(ctdb_repair, "apply_repair", waiting)
    dialog = EngineResultsDialog(
        context.original, plan=context.plan, provider=provider_for(tmp_path)
    )
    qtbot.addWidget(dialog)
    dialog.show()
    assert dialog.repair_panel is not None
    dialog.repair_panel.proposal = proposal
    dialog.repair_panel.apply_repair()
    qtbot.waitUntil(entered.is_set)
    dialog.close()
    qtbot.waitUntil(lambda: not dialog.busy)
    assert not dialog.isVisible()
    assert all(path.read_bytes() == data for path, data in before.items())
    assert not context.source.path.exists()


def test_repair_preserves_unverified_first_track_pregap(tmp_path: Path) -> None:
    from support.ctdb import pcm

    from openaudiocopy.core.models.disc import DiscLayout, DiscTrack

    prefix = pcm(2)
    layout = DiscLayout(
        "with-htoa",
        (
            DiscTrack(
                1,
                SectorAddress(2),
                SectorAddress(22),
                indices=(TrackIndex(0, SectorAddress(0)),),
            ),
            DiscTrack(2, SectorAddress(22), SectorAddress(135)),
        ),
        SectorAddress(135),
    )
    source = VirtualDrive(layout, MemoryPcm(prefix + damage()))
    xml = tmp_path / "ctdb.xml"
    xml.write_bytes(response())
    plan = make_plan(
        source.info,
        layout,
        [1, 2],
        {},
        tmp_path,
        ExtractionSettings(
            use_accuraterip=False, use_ctdb=True, allow_ctdb_repair=True
        ),
        ctdb_file=xml,
        output_mode=OutputMode.IMAGE,
    )
    result = run_extraction(plan, source, CancellationToken())
    assert result.phase == JobPhase.COMPLETED, result.failure
    provider = provider_for(tmp_path)
    context = prepare_repair(
        plan, result, provider, FetchMode.ONLINE, CancellationToken()
    )
    proposal = assess_repair(
        context, 42, provider, FetchMode.ONLINE, CancellationToken()
    )
    outcome = apply_repair(proposal, CancellationToken())
    assert len(outcome.outputs) == 1
    with wave.open(str(outcome.outputs[0].path)) as audio:
        assert audio.readframes(audio.getnframes()) == prefix + ORIGINAL
