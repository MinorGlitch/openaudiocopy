"""The existing trim checkbox controls actual audio rather than only persistence."""

import base64
import struct
import zlib
from dataclasses import replace
from pathlib import Path

import pytest
from PySide6.QtWidgets import QFileDialog
from pytestqt.qtbot import QtBot
from support.audio import read_wave
from support.ctdb_repair import ORIGINAL, accumulator, drive
from support.encoding import decode
from support.extraction_jobs import run_extraction
from support.extraction_window import status_lines
from support.http import ScriptedTransport
from support.indexed_disc import interval
from support.oracles.processing import reference_trim
from support.playback import player
from support.silence_trimming import PCM, trim_drive
from support.windows import make_window

from openaudiocopy.application.repair_apply import apply_repair
from openaudiocopy.application.repair_prepare import assess_repair, prepare_repair
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import JobPhase, PassComparison
from openaudiocopy.core.models.catalog import CatalogSettings
from openaudiocopy.core.models.normalization import NormalizationSettings
from openaudiocopy.core.models.operation import ExtractionOperation
from openaudiocopy.core.models.output import OutputMode
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.core.repair.ctdb.records import LANES
from openaudiocopy.devices.virtual import FaultKind, MemoryPcm, ReadFault, VirtualDrive
from openaudiocopy.external.cache import ResponseCache
from openaudiocopy.external.ctdb.provider import CTDBProvider
from openaudiocopy.external.http import Response
from openaudiocopy.external.resources import FetchMode, ResourceClient
from openaudiocopy.outputs.report import result_text
from openaudiocopy.playback.audition import saved_auditions
from openaudiocopy.ui.workflows.audition import AuditionDialog
from openaudiocopy.ui.workflows.engine_extraction import (
    EngineExtractionDialog,
    EngineResultsDialog,
)


@pytest.mark.parametrize("compressed", [False, True])
def test_profile_trim_setting_reaches_extraction(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, compressed: bool
) -> None:
    window = make_window(qtbot, tmp_path)
    window.controller.load_drive(trim_drive())
    window.controller.settings.update({"extraction/trim_silence": True})
    monkeypatch.setattr(
        QFileDialog, "getExistingDirectory", lambda *args: str(tmp_path)
    )
    try:
        window.controller.execute("copy_compressed" if compressed else "copy_wav")
        dialog = window.active_dialog
        assert isinstance(dialog, EngineExtractionDialog) and dialog.plan.effective_trim
        messages = status_lines(dialog)
        qtbot.waitUntil(lambda: dialog.job_result is not None, timeout=15000)
        result = dialog.job_result
        assert result and result.phase == JobPhase.COMPLETED, result
        assert (
            decode(result.outputs[0].path)
            if compressed
            else read_wave(result.outputs[0].path)
        ) == reference_trim(PCM)[0]
        read = result.tracks[0].passes[0]
        assert (
            read.digest
            and window.controller.disc.tracks[0].copy_crc == read.digest.crc32
        )
        assert any("Source Copy CRC" in text for text in messages)
        assert any("Output Copy CRC" in text for text in messages)
    finally:
        window.close()
        qtbot.waitUntil(lambda: not window.isVisible())


@pytest.mark.parametrize(
    "mode",
    [OutputMode.TRACKS, OutputMode.CATALOG, OutputMode.RANGE, OutputMode.INDICES],
)
def test_saved_auditions_use_each_trimmed_file_length(
    tmp_path: Path, mode: OutputMode
) -> None:
    source = VirtualDrive(
        trim_drive().layout,
        MemoryPcm(PCM),
        faults=(
            ReadFault(
                1,
                FaultKind.CORRUPT,
                corrupt_frames=(2 * 588,),
                disc_relative=True,
            ),
        ),
    )
    plan = make_plan(
        source.info,
        source.layout,
        [1],
        {},
        tmp_path,
        ExtractionSettings(use_accuraterip=False),
        output_mode=mode,
        operation=ExtractionOperation.TEST_COPY,
        selection=interval(0, 12) if mode == OutputMode.RANGE else None,
        catalog=CatalogSettings(0, 15, 0, 0) if mode == OutputMode.CATALOG else None,
        trim_silence=True,
    )
    result = run_extraction(plan, source, CancellationToken())
    assert result.failure is None
    assert result.tracks[0].comparison == PassComparison.MISMATCH
    auditions = saved_auditions(result, plan)
    assert len(auditions) == len(result.outputs)
    for audition in auditions:
        output = next(item for item in result.outputs if item.path == audition.path)
        assert audition.whole.start == 0
        assert audition.whole.end == output.digest.frames
        assert audition.whole.frames == len(read_wave(output.path)) // 4


def test_catalog_log_distinguishes_source_retained_and_rendered_crcs(
    tmp_path: Path,
) -> None:
    source = trim_drive()
    plan = make_plan(
        source.info,
        source.layout,
        [1],
        {},
        tmp_path,
        ExtractionSettings(use_accuraterip=False),
        output_mode=OutputMode.CATALOG,
        catalog=CatalogSettings(0, 15, 2, 2),
        normalization=NormalizationSettings(enabled=True),
        operation=ExtractionOperation.TEST_COPY,
        trim_silence=True,
    )
    result = run_extraction(plan, source, CancellationToken())
    assert result.failure is None
    rendered = read_wave(result.outputs[0].path)
    retained = reference_trim(PCM)[0]
    checksums = {f"{zlib.crc32(pcm):08X}" for pcm in (PCM, retained, rendered)}
    assert len(checksums) == 3

    text = result_text(result)
    for kind in ("Test", "Copy"):
        assert f"     {kind} CRC {zlib.crc32(retained):08X}\n" in text
        assert f"     Source {kind} CRC {zlib.crc32(PCM):08X}\n" in text
        assert f"     Output {kind} CRC {zlib.crc32(rendered):08X}\n" in text


def test_repair_refreshes_audition_geometry_when_trim_changes(
    qtbot: QtBot, tmp_path: Path
) -> None:
    # Track 2 starts with silence. A single erroneous sample makes its first
    # sector audible until CTDB repairs it, changing the published file length.
    clean = ORIGINAL[: 20 * 2352] + bytes(2352) + ORIGINAL[21 * 2352 :]
    damaged = bytearray(clean)
    damaged[20 * 2352] = 2
    source = VirtualDrive(
        drive().layout,
        MemoryPcm(bytes(damaged)),
        faults=(
            ReadFault(
                3,
                FaultKind.CORRUPT,
                corrupt_frames=(20 * 588,),
                disc_relative=True,
            ),
        ),
    )

    # A synthetic service record isolates integration; algorithm conformance is
    # covered by the fixed CTDB fixture used by test_ctdb_repair.
    reference = accumulator(clean)
    columns = [reference.column(0, lane) for lane in range(LANES)]
    recovery = b"".join(
        struct.pack(f"<{LANES}H", *(column[i] for column in columns)) for i in range(16)
    )
    signature = base64.b64encode(struct.pack("<16H", *columns[0])).decode()
    lookup = tmp_path / "ctdb.xml"
    lookup.write_text(
        '<ctdb xmlns="http://db.cuetools.net/ns/mmd-1.0#">'
        f'<entry id="42" confidence="9" crc32="{reference.crc(0):08X}" '
        f'npar="16" stride="5880" syndrome="{signature}" '
        'hasparity="http://p.cuetools.net/42" toc="0:20:133"/></ctdb>'
    )
    plan = make_plan(
        source.info,
        source.layout,
        [1, 2],
        {},
        tmp_path,
        ExtractionSettings(
            use_accuraterip=False, use_ctdb=True, allow_ctdb_repair=True
        ),
        trim_silence=True,
        operation=ExtractionOperation.TEST_COPY,
        ctdb_file=lookup,
    )
    result = run_extraction(plan, source, CancellationToken())
    assert result.failure is None
    assert result.repair_audio is not None
    assert result.tracks[1].comparison == PassComparison.MISMATCH
    before = saved_auditions(result, plan)
    assert len(before) == 1

    provider = CTDBProvider(
        ResourceClient(
            ScriptedTransport(Response(200, recovery)),
            ResponseCache(tmp_path / "cache.sqlite"),
        )
    )
    cancel = CancellationToken()
    proposal = assess_repair(
        prepare_repair(plan, result, provider, FetchMode.ONLINE, cancel),
        42,
        provider,
        FetchMode.ONLINE,
        cancel,
    )
    with player(qtbot) as (playback, _outputs):
        dialog = EngineResultsDialog(
            result, plan=plan, provider=provider, playback=playback
        )
        qtbot.addWidget(dialog)
        outcome = apply_repair(proposal, cancel)
        after = saved_auditions(replace(result, outputs=outcome.outputs), plan)
        assert len(after) == 1
        assert before[0].whole.frames - after[0].whole.frames == 588

        dialog._repair_completed(outcome)
        dialog.errors_button.click()
        audition = dialog.findChild(AuditionDialog)
        assert audition is not None
        assert tuple(choice[0] for choice in audition.choices.values()) == after
        audition.accept()
