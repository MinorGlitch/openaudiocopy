"""Repair is a checked replacement, with immutable original read results."""

import json
import wave
from pathlib import Path

import pytest
from core.test_selected_extraction import interval
from external.test_accuraterip_provider import Transport
from extraction_jobs import start_job
from fixtures.ctdb.repair.helpers import ORIGINAL, RECOVERY, drive, response

from openaudiocopy.application.repair_apply import apply_repair
from openaudiocopy.application.repair_model import RepairProposal
from openaudiocopy.application.repair_prepare import assess_repair, prepare_repair
from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.jobs.model import JobPhase
from openaudiocopy.core.models.audio import MissingSamples
from openaudiocopy.core.models.catalog import CatalogSettings
from openaudiocopy.core.models.encoding import OutputPreset
from openaudiocopy.core.models.output import OutputMode
from openaudiocopy.core.models.playlist import PlaylistSettings
from openaudiocopy.core.models.units import SampleFrameOffset
from openaudiocopy.core.models.verification import VerificationStatus
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.external.cache import ResponseCache
from openaudiocopy.external.ctdb.provider import CTDBProvider
from openaudiocopy.external.http import Response
from openaudiocopy.external.resources import FetchMode, ResourceClient
from openaudiocopy.outputs.logfile import read_report


def setup_repair(
    tmp_path: Path,
    mode: OutputMode = OutputMode.TRACKS,
    *,
    catalog: CatalogSettings | None = None,
    report_checksum: bool = True,
    private_report_paths: bool = True,
    write_report: bool = True,
    eac_log_compatibility: bool = False,
    encodings: tuple[OutputPreset, ...] = (),
    keep_wave: bool = False,
    playlist: PlaylistSettings | None = None,
) -> RepairProposal:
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
            use_accuraterip=False, use_ctdb=True, allow_ctdb_repair=True
        ),
        ctdb_file=local,
        output_mode=mode,
        catalog=(catalog or CatalogSettings(0, 9999, 0, 0))
        if mode == OutputMode.CATALOG
        else None,
        selection=interval(0, source.layout.lead_out)
        if mode == OutputMode.RANGE
        else None,
        create_cue=mode in (OutputMode.TRACKS, OutputMode.IMAGE),
        report_checksum=report_checksum,
        private_report_paths=private_report_paths,
        write_report=write_report,
        eac_log_compatibility=eac_log_compatibility,
        encodings=encodings,
        keep_wave=keep_wave,
        playlist=playlist or PlaylistSettings(),
    )
    result = start_job(plan, source, CancellationToken(), lambda _event: None)
    assert result.phase == JobPhase.COMPLETED, result.failure
    assert result.repair_audio is not None
    transport = Transport(Response(200, RECOVERY))
    provider = CTDBProvider(
        ResourceClient(transport, ResponseCache(tmp_path / "cache.sqlite"))
    )
    context = prepare_repair(
        plan, result, provider, FetchMode.ONLINE, CancellationToken()
    )
    return assess_repair(context, 42, provider, FetchMode.ONLINE, CancellationToken())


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
    result = start_job(plan, source, token)
    assert result.phase == JobPhase.COMPLETED
    assert result.ctdb[0].status == VerificationStatus.INCOMPLETE
    assert result.repair_audio is not None and result.repair_audio.missing_ranges
    assert result.log_path is not None
    original_log = result.log_path.read_bytes()
    provider = CTDBProvider(
        ResourceClient(
            Transport(Response(200, RECOVERY)),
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
    result = start_job(plan, source, CancellationToken())
    assert result.phase == JobPhase.COMPLETED
    assert result.ctdb[0].status == VerificationStatus.INCOMPLETE
    assert result.repair_audio is None
    assert not (plan.output_directory / ".repair").exists()
