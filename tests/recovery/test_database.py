"""Database recovery preserves failed reads and publishes only checked audio."""

import json
import wave
from dataclasses import replace
from pathlib import Path

import pytest
from core.test_accuraterip_extraction import RESPONSE, TOTAL, disc, pcm
from core.test_pressing_extraction import response as pressing_response
from core.test_secure_reader import LOW
from external.test_accuraterip_provider import Transport
from fixtures.ctdb.repair.helpers import ORIGINAL, RECOVERY, damage, drive, response
from mp3.test_codec import decode
from recovery.jobs import recover_job, start_job

from openaudiocopy.audiofiles.source import FileSource
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import JobPhase
from openaudiocopy.core.models.encoding import Mp3Settings, OutputPreset
from openaudiocopy.core.models.output import OutputMode
from openaudiocopy.core.models.recovery import ReadMode
from openaudiocopy.core.models.units import SectorCount
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.devices.virtual import FaultKind, MemoryPcm, ReadFault, VirtualDrive
from openaudiocopy.external.cache import ResponseCache
from openaudiocopy.external.ctdb.provider import CTDBProvider
from openaudiocopy.external.http import Response
from openaudiocopy.external.resources import FetchMode, ResourceClient
from openaudiocopy.outputs.logfile import read_report


def flagged(source: VirtualDrive, data: bytes, frame: int) -> VirtualDrive:
    return VirtualDrive(
        source.layout,
        MemoryPcm(data),
        faults=tuple(
            ReadFault(
                i, FaultKind.C2_ERROR, c2_masks=((frame, 0xF),), disc_relative=True
            )
            for i in range(1, 1000)
        ),
    )


@pytest.mark.parametrize("image", (False, True))
@pytest.mark.parametrize("offset", (0, -113, 113))
def test_accuraterip_confirms_candidate_but_does_not_replace_failed_pass(
    tmp_path: Path, image: bool, offset: int
) -> None:
    source = flagged(disc(), pcm(0, TOTAL), 6500)
    local = tmp_path / "accuraterip.bin"
    local.write_bytes(pressing_response((offset,)) if offset else RESPONSE)
    plan = make_plan(
        source.info,
        source.layout,
        [1, 2, 3],
        {},
        tmp_path,
        ExtractionSettings(
            read_sectors=SectorCount(32),
            read_mode=ReadMode.SECURE,
            secure=replace(LOW, use_c2=True),
        ),
        accuraterip_file=local,
        output_mode=OutputMode.IMAGE if image else OutputMode.TRACKS,
    )
    previous = start_job(plan, source, CancellationToken())
    assert previous.phase == JobPhase.FAILED and previous.saved_audio is not None
    assert previous.log_path is not None
    log = read_report(previous.log_path)
    outcome = recover_job(
        plan,
        source,
        CancellationToken(),
        lambda _: None,
        accuraterip=None,
        ctdb=None,
        mode=FetchMode.OFFLINE,
    )
    result = outcome.result
    recovery = result.database_recovery[-1]
    assert recovery.completed, recovery.detail
    assert recovery.method == "AccurateRip"
    assert (
        result.phase == JobPhase.FAILED
        and result.tracks[0].passes == previous.tracks[0].passes
    )
    assert recovery.uncertain and recovery.checked
    output = bytearray()
    for item in result.outputs:
        with wave.open(str(item.path)) as audio:
            output.extend(audio.readframes(audio.getnframes()))
    assert output == pcm(0, TOTAL)
    assert result.log_path is not None
    saved_log = read_report(result.log_path)
    assert saved_log.startswith(log)
    supplement = saved_log[len(log) :]
    assert "Database recovery" in supplement
    assert "Original Test and Copy results above remain unchanged." in supplement
    for number, verification in recovery.accuraterip:
        if offset:
            assert verification.status == "Mismatched"
            assert verification.pressings is not None
            match = verification.pressings.matches[0]
            assert (match.offset_frames, match.confidence) == (offset, 9)
            assert f"Track {number:2d}: AccurateRip Verified at offset" in supplement
            assert (
                f"Accurately ripped (confidence 9)  [{match.checksum:08X}]  "
                f"(AR v1, offset {offset:+d} samples)"
            ) in supplement
        else:
            assert f"Track {number:2d}: AccurateRip Verified" in supplement
    assert "AccurateRip Mismatched" not in supplement
    assert not list(plan.output_directory.glob(".database-recovery-*"))
    assert result.saved_audio is None
    assert not previous.saved_audio.path.exists()


@pytest.mark.parametrize("frame", (100, TOTAL - 100))
def test_database_match_cannot_confirm_unchecked_disc_edges(
    tmp_path: Path, frame: int
) -> None:
    source = flagged(disc(), pcm(0, TOTAL), frame)
    local = tmp_path / "accuraterip.bin"
    local.write_bytes(RESPONSE)
    plan = make_plan(
        source.info,
        source.layout,
        [1, 2, 3],
        {},
        tmp_path,
        ExtractionSettings(
            read_sectors=SectorCount(32),
            read_mode=ReadMode.SECURE,
            secure=replace(LOW, use_c2=True),
        ),
        accuraterip_file=local,
    )
    previous = start_job(plan, source, CancellationToken())
    outcome = recover_job(
        plan,
        source,
        CancellationToken(),
        lambda _: None,
        accuraterip=None,
        ctdb=None,
        mode=FetchMode.OFFLINE,
    )
    assert not outcome.result.database_recovery[-1].completed
    assert outcome.result.outputs == previous.outputs


@pytest.mark.parametrize("mode", (OutputMode.TRACKS, OutputMode.IMAGE))
@pytest.mark.parametrize("codec", ("wav", "flac", "mp3"))
@pytest.mark.parametrize("read_sectors", (1, 32))
def test_ctdb_repairs_candidate_and_keeps_original_failures(
    tmp_path: Path, mode: OutputMode, codec: str, read_sectors: int
) -> None:
    presets = {
        "wav": (),
        "flac": (OutputPreset(),),
        "mp3": (OutputPreset(identifier="mp3", settings=Mp3Settings()),),
    }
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
            read_sectors=SectorCount(read_sectors),
            read_mode=ReadMode.SECURE,
            secure=replace(LOW, use_c2=True),
            use_accuraterip=False,
            use_ctdb=True,
            allow_ctdb_repair=True,
        ),
        ctdb_file=local,
        output_mode=mode,
        encodings=presets[codec],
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
    recovery = outcome.result.database_recovery[-1]
    assert recovery.completed, recovery.detail
    assert recovery.repair is not None and len(recovery.repair.corrections) == 5
    output = bytearray()
    for item in outcome.result.outputs:
        source_file = FileSource.inspect(item.path)
        assert source_file.frames == item.digest.frames
        if codec != "wav":
            assert item.validation is not None
        if codec != "mp3":
            output.extend(decode(item.path))
    if codec != "mp3":
        assert output == ORIGINAL
    manifest = json.loads((plan.output_directory / plan.manifest_filename).read_text())
    assert manifest["result"]["before_database_recovery"]["phase"] == "Failed"
    assert manifest["result"]["database_recovery"][-1]["status"] == "Completed"
