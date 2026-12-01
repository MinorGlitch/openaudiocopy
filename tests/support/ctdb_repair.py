"""A completed extraction prepared for CTDB repair, and an offline refusal."""

import base64
import json
import struct
from pathlib import Path

import pytest

from openaudiocopy.application.repair_model import RepairProposal
from openaudiocopy.application.repair_prepare import assess_repair, prepare_repair
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import JobPhase
from openaudiocopy.core.models.catalog import CatalogSettings
from openaudiocopy.core.models.disc import DiscLayout, DiscTrack
from openaudiocopy.core.models.encoding import OutputPreset
from openaudiocopy.core.models.output import OutputMode
from openaudiocopy.core.models.playlist import PlaylistSettings
from openaudiocopy.core.models.units import SectorAddress
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.core.repair.ctdb.records import RecoveryRecord, parse_recovery
from openaudiocopy.core.verification.ctdb.accumulator import CTDBAccumulator
from openaudiocopy.core.verification.ctdb.disc import CTDBDisc
from openaudiocopy.core.verification.ctdb.model import CTDBEntry
from openaudiocopy.devices.virtual import MemoryPcm, VirtualDrive
from openaudiocopy.external.cache import ResponseCache
from openaudiocopy.external.ctdb.provider import CTDBProvider
from openaudiocopy.external.http import Request, Response
from openaudiocopy.external.resources import FetchMode, ResourceClient
from support.ctdb import pcm
from support.extraction_jobs import run_extraction
from support.http import ScriptedTransport
from support.indexed_disc import interval

DIRECTORY = Path(__file__).parents[1] / "fixtures" / "ctdb" / "repair"
REFERENCE = json.loads((DIRECTORY / "reference.json").read_text())
CHECKS = REFERENCE["rows"][0]["checks"]
DISC = CTDBDisc(0, (0, 20), 133)
ORIGINAL = pcm(133)
RECOVERY = (DIRECTORY / "recovery.bin").read_bytes()


def recovery() -> RecoveryRecord:
    row = next(row for row in CHECKS if row["offset"] == 0)
    entry = CTDBEntry(
        identifier=42,
        confidence=9,
        crc32=int(row["crc32"], 16),
        syndrome=struct.unpack("<16H", base64.b64decode(row["syndrome"])),
        recovery_url="http://p.cuetools.net/42",
        recovery_symbols=16,
    )
    return parse_recovery(RECOVERY, entry)


def response() -> bytes:
    row = next(row for row in CHECKS if row["offset"] == 0)
    return (
        '<ctdb xmlns="http://db.cuetools.net/ns/mmd-1.0#">'
        f'<entry id="42" confidence="9" crc32="{row["crc32"]}" '
        f'npar="16" stride="5880" syndrome="{row["syndrome"]}" '
        'hasparity="http://p.cuetools.net/42" toc="0:20:133"/>'
        "<metadata/></ctdb>"
    ).encode()


def damage(words: tuple[int, ...] = (13000, 24001, 59000, 59997, 99998)) -> bytes:
    data = bytearray(ORIGINAL)
    for index, word in enumerate(words):
        value = int.from_bytes(data[word * 2 : word * 2 + 2], "little")
        data[word * 2 : word * 2 + 2] = (value ^ (index + 137)).to_bytes(2, "little")
    return bytes(data)


def drive(data: bytes | None = None) -> VirtualDrive:
    layout = DiscLayout(
        "ctdb-repair-fixture",
        (
            DiscTrack(1, SectorAddress(0), SectorAddress(20)),
            DiscTrack(2, SectorAddress(20), SectorAddress(133)),
        ),
        SectorAddress(133),
    )
    return VirtualDrive(layout, MemoryPcm(data if data is not None else damage()))


def refuse_offline_request(request: Request, cancel: CancellationToken) -> Response:
    pytest.fail(f"Offline repair attempted a network request: {request.url}")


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
    result = run_extraction(plan, source, CancellationToken(), lambda _event: None)
    assert result.phase == JobPhase.COMPLETED, result.failure
    assert result.repair_audio is not None
    transport = ScriptedTransport(Response(200, RECOVERY))
    provider = CTDBProvider(
        ResourceClient(transport, ResponseCache(tmp_path / "cache.sqlite"))
    )
    context = prepare_repair(
        plan, result, provider, FetchMode.ONLINE, CancellationToken()
    )
    return assess_repair(context, 42, provider, FetchMode.ONLINE, CancellationToken())


def accumulator(data: bytes, *, observed: bool = True) -> CTDBAccumulator:
    audio = CTDBAccumulator(DISC)
    for byte in range(0, len(data), 997 * 4):
        audio.update(byte // 4, data[byte : byte + 997 * 4], observed=observed)
    return audio
