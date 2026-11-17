"""Independent checks of staged database recovery versus journaled CTDB repair."""

from dataclasses import replace
from pathlib import Path

import pytest
from core.test_secure_reader import LOW
from external.test_accuraterip_provider import Transport
from fixtures.ctdb.repair.helpers import ORIGINAL, RECOVERY, damage, drive, response
from mp3.test_codec import decode
from recovery.jobs import recover_job, start_job
from recovery.test_database import flagged
from test_ctdb_repair_integration import setup_repair

from openaudiocopy.application.repair_apply import apply_repair
from openaudiocopy.audiofiles.source import FileSource
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import JobPhase
from openaudiocopy.core.models.encoding import Mp3Settings, OutputPreset
from openaudiocopy.core.models.output import OutputMode
from openaudiocopy.core.models.playlist import PlaylistSettings
from openaudiocopy.core.models.recovery import ReadMode
from openaudiocopy.core.models.units import SectorCount
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.external.cache import ResponseCache
from openaudiocopy.external.ctdb.provider import CTDBProvider
from openaudiocopy.external.http import Response
from openaudiocopy.external.resources import FetchMode, ResourceClient
from openaudiocopy.outputs.logfile import read_report

PRESETS = (OutputPreset(), OutputPreset(identifier="mp3", settings=Mp3Settings()))


@pytest.mark.parametrize("mode", (OutputMode.TRACKS, OutputMode.IMAGE))
def test_database_recovery_publishes_wave_two_encoders_and_their_cues(
    tmp_path: Path, mode: OutputMode
) -> None:
    source = flagged(drive(), damage(), 9000)
    local = tmp_path / "ctdb.xml"
    local.write_bytes(response())
    provider = CTDBProvider(
        ResourceClient(
            Transport(Response(200, RECOVERY)), ResponseCache(tmp_path / "cache.sqlite")
        )
    )
    plan = make_plan(
        source.info,
        source.layout,
        [1, 2],
        {},
        tmp_path,
        ExtractionSettings(
            read_sectors=SectorCount(32),
            read_mode=ReadMode.SECURE,
            secure=replace(LOW, use_c2=True),
            use_accuraterip=False,
            use_ctdb=True,
            allow_ctdb_repair=True,
        ),
        ctdb_file=local,
        output_mode=mode,
        encodings=PRESETS,
        keep_wave=True,
        create_cue=True,
        playlist=PlaylistSettings(enabled=True),
    )
    previous = start_job(plan, source, CancellationToken())
    assert previous.phase == JobPhase.FAILED
    outcome = recover_job(
        plan,
        source,
        CancellationToken(),
        lambda _: None,
        accuraterip=None,
        ctdb=provider,
        mode=FetchMode.ONLINE,
    )
    result = outcome.result
    assert result.database_recovery[-1].completed, result.database_recovery[-1].detail
    assert len(result.outputs) == 3 * len(plan.output.files)
    assert len(result.cue_sheets) == 3
    assert len(result.playlists) == 3
    assert set(result.playlists).isdisjoint(result.cue_sheets)
    for suffix in (".wav", ".flac", ".mp3"):
        outputs = [item for item in result.outputs if item.path.suffix == suffix]
        assert len(outputs) == len(plan.output.files)
        assert all(
            FileSource.inspect(item.path).frames == item.digest.frames
            for item in outputs
        )
        if suffix != ".mp3":
            assert b"".join(decode(item.path) for item in outputs) == ORIGINAL
        if suffix != ".wav":
            assert all(item.validation is not None for item in outputs)
    assert all(path.exists() for path in result.cue_sheets)
    assert all(path.exists() for path in result.playlists)
    assert result.saved_audio is None
    assert result.log_path is not None
    assert "Database recovery" in read_report(result.log_path)
    assert not list(plan.output_directory.glob(".database-recovery-*"))


@pytest.mark.parametrize("mode", (OutputMode.TRACKS, OutputMode.IMAGE))
def test_existing_repair_keeps_journaled_multiple_outputs_and_cleanup(
    tmp_path: Path, mode: OutputMode
) -> None:
    proposal = setup_repair(tmp_path, mode, encodings=PRESETS, keep_wave=True)
    result = proposal.context.original
    paths = {item.path for item in result.outputs}
    cues = {path: path.read_bytes() for path in result.cue_sheets}
    outcome = apply_repair(proposal, CancellationToken())
    assert {item.path for item in outcome.outputs} == paths
    assert all(path.exists() for path in paths)
    assert all(path.read_bytes() == content for path, content in cues.items())
    for suffix in (".wav", ".flac"):
        assert (
            b"".join(
                decode(item.path)
                for item in outcome.outputs
                if item.path.suffix == suffix
            )
            == ORIGINAL
        )
    assert all(
        item.validation is not None
        for item in outcome.outputs
        if item.preset is not None
    )
    assert not proposal.context.source.path.exists()
    assert outcome.retained_audio is None
    assert not list(proposal.context.plan.output_directory.glob(".repair-stage-*"))


def test_cancelled_encoding_keeps_prior_outputs_and_allows_database_recovery_retry(
    tmp_path: Path,
) -> None:
    source = flagged(drive(), damage(), 30000)
    local = tmp_path / "ctdb.xml"
    local.write_bytes(response())
    provider = CTDBProvider(
        ResourceClient(
            Transport(Response(200, RECOVERY)), ResponseCache(tmp_path / "cache.sqlite")
        )
    )
    plan = make_plan(
        source.info,
        source.layout,
        [1, 2],
        {},
        tmp_path,
        ExtractionSettings(
            read_sectors=SectorCount(32),
            read_mode=ReadMode.SECURE,
            secure=replace(LOW, use_c2=True),
            use_accuraterip=False,
            use_ctdb=True,
            allow_ctdb_repair=True,
        ),
        ctdb_file=local,
        encodings=PRESETS,
        keep_wave=True,
        create_cue=True,
    )
    previous = start_job(plan, source, CancellationToken())
    assert previous.phase == JobPhase.FAILED and len(previous.outputs) == 3
    original_files = {item.path: item.path.read_bytes() for item in previous.outputs}
    token = CancellationToken()

    def cancel_encoding(message: str) -> None:
        if message == "Encoding and checking output":
            token.cancel()

    stopped = recover_job(
        plan,
        source,
        token,
        cancel_encoding,
        accuraterip=None,
        ctdb=provider,
        mode=FetchMode.ONLINE,
    ).result
    assert stopped.database_recovery[-1].status == "Cancelled"
    assert stopped.outputs == previous.outputs
    assert all(path.read_bytes() == data for path, data in original_files.items())
    assert stopped.saved_audio is not None and stopped.saved_audio.path.exists()
    assert not list(plan.output_directory.glob(".database-recovery-*"))
    resumed = recover_job(
        plan,
        source,
        CancellationToken(),
        lambda _: None,
        accuraterip=None,
        ctdb=provider,
        mode=FetchMode.ONLINE,
    ).result
    assert resumed.database_recovery[-1].completed, resumed.database_recovery[-1].detail
    assert len(resumed.outputs) == 6
    assert len(resumed.cue_sheets) == 3
    assert not list(plan.output_directory.glob(".database-recovery-*"))
    for suffix in (".wav", ".flac"):
        outputs = [item for item in resumed.outputs if item.path.suffix == suffix]
        assert b"".join(decode(item.path) for item in outputs) == ORIGINAL
