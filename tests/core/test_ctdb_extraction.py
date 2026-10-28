"""Whole-disc CTDB verification through the actual extraction pipeline."""

import json
import wave
from pathlib import Path

import pytest
from fixtures.ctdb.helpers import drive, pcm, response

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import JobPhase, JobProgress
from openaudiocopy.core.jobs.runner import ExtractionJob
from openaudiocopy.core.models.audio import GapPolicy, MissingSamples
from openaudiocopy.core.models.disc import DiscLayout, DiscSession, DiscTrack, TrackKind
from openaudiocopy.core.models.operation import ExtractionOperation, ReadPass
from openaudiocopy.core.models.output import OutputMode
from openaudiocopy.core.models.recovery import ReadMode
from openaudiocopy.core.models.units import (
    SampleFrameOffset,
    SectorAddress,
    SectorCount,
)
from openaudiocopy.core.models.verification import VerificationStatus
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.core.verification.ctdb.disc import disc_geometry
from openaudiocopy.core.verification.ctdb.model import CTDBSnapshot
from openaudiocopy.core.verification.ctdb.records import parse_database
from openaudiocopy.core.verification.lookup import LookupStatus
from openaudiocopy.devices.virtual import MemoryPcm, VirtualDrive
from openaudiocopy.outputs.logfile import read_report


def snapshot(source: VirtualDrive) -> CTDBSnapshot:
    disc = disc_geometry(source.layout)
    return CTDBSnapshot(
        disc, LookupStatus.AVAILABLE, "fixture", parse_database(response(), disc)
    )


@pytest.mark.parametrize("mode", list(ReadMode))
@pytest.mark.parametrize("gaps", list(GapPolicy))
@pytest.mark.parametrize("block", [1, 17])
@pytest.mark.parametrize("image", [False, True])
def test_ctdb_reuses_corrected_canonical_audio_across_passes(
    tmp_path: Path, mode: ReadMode, gaps: GapPolicy, block: int, image: bool
) -> None:
    source = drive()
    plan = make_plan(
        source.info,
        source.layout,
        [1, 2],
        {},
        tmp_path,
        ExtractionSettings(
            read_mode=mode,
            gap_policy=gaps,
            read_sectors=SectorCount(block),
            use_accuraterip=False,
            use_ctdb=True,
        ),
        operation=ExtractionOperation.TEST_COPY,
        output_mode=OutputMode.IMAGE if image else OutputMode.TRACKS,
    )
    result = ExtractionJob(
        plan, source, CancellationToken(), ctdb=snapshot(source)
    ).run()
    assert result.phase == JobPhase.COMPLETED, result.failure
    assert [r.kind for r in result.ctdb] == [ReadPass.TEST, ReadPass.COPY]
    assert all(r.status == VerificationStatus.VERIFIED for r in result.ctdb), (
        result.ctdb
    )
    assert all(r.matches[0].offset_frames == 0 for r in result.ctdb)
    assert all(
        t.accuraterip.status == VerificationStatus.NOT_RUN for t in result.tracks
    )
    for output, file in zip(result.outputs, plan.output.files, strict=True):
        with wave.open(str(output.path), "rb") as wav:
            expected = b"".join(
                pcm(83)[span.source.start * 4 : span.source.end * 4]
                for span in file.spans
            )
            assert wav.readframes(wav.getnframes()) == expected
    assert result.directory and result.log_path
    manifest = json.loads((result.directory / "job.json").read_text())
    assert manifest["schema_version"] == 1
    assert len(manifest["result"]["ctdb"]) == 2
    assert manifest["result"]["ctdb"][0]["checksum_window"] == {
        "start": 5880,
        "end": 41160,
    }
    assert "---- CUETools DB verification" in read_report(result.log_path)


@pytest.mark.parametrize("correction", [-17, 17])
def test_ctdb_comparison_offset_never_changes_drive_correction(
    tmp_path: Path, correction: int
) -> None:
    source = drive()
    plan = make_plan(
        source.info,
        source.layout,
        [1, 2],
        {},
        tmp_path,
        ExtractionSettings(
            use_ctdb=True,
            read_offset_frames=SampleFrameOffset(correction),
            missing_samples=MissingSamples.PAD_SILENCE,
        ),
    )
    result = ExtractionJob(
        plan, source, CancellationToken(), ctdb=snapshot(source)
    ).run()
    assert result.phase == JobPhase.COMPLETED
    assert result.ctdb[0].status == VerificationStatus.VERIFIED
    assert result.ctdb[0].matches[0].offset_frames == -correction
    assert result.details and result.details.settings.read_offset_frames == correction


def test_partial_disc_and_cancelled_pass_do_not_verify(tmp_path: Path) -> None:
    source = drive()
    plan = make_plan(
        source.info, source.layout, [2], {}, tmp_path, ExtractionSettings(use_ctdb=True)
    )
    result = ExtractionJob(
        plan, source, CancellationToken(), ctdb=snapshot(source)
    ).run()
    assert result.phase == JobPhase.COMPLETED
    assert result.ctdb[0].status == VerificationStatus.INCOMPLETE
    assert not result.ctdb[0].matches

    plan = make_plan(
        source.info,
        source.layout,
        [1, 2],
        {},
        tmp_path,
        ExtractionSettings(use_ctdb=True),
        operation=ExtractionOperation.TEST_COPY,
    )
    cancel = CancellationToken()

    def progress(event: JobProgress) -> None:
        if event.track_number == 2 and event.phase == JobPhase.READING:
            cancel.cancel()

    result = ExtractionJob(plan, source, cancel, progress, ctdb=snapshot(source)).run()
    assert result.phase == JobPhase.CANCELLED
    assert (
        result.ctdb[0].kind == ReadPass.TEST
        and result.ctdb[0].status == VerificationStatus.VERIFIED
    )
    assert (
        result.ctdb[1].kind == ReadPass.COPY
        and result.ctdb[1].status == VerificationStatus.INCOMPLETE
    )


def test_cd_extra_uses_audio_session_leadout(tmp_path: Path) -> None:
    original = drive()
    layout = DiscLayout(
        "cd-extra",
        (
            *original.layout.tracks,
            DiscTrack(
                3, SectorAddress(11483), SectorAddress(11600), kind=TrackKind.DATA
            ),
        ),
        SectorAddress(11600),
        (
            DiscSession(1, 1, 2, SectorAddress(83)),
            DiscSession(2, 3, 3, SectorAddress(11600)),
        ),
    )
    source = VirtualDrive(layout, MemoryPcm(pcm(83)))
    plan = make_plan(
        source.info, layout, [1, 2], {}, tmp_path, ExtractionSettings(use_ctdb=True)
    )
    result = ExtractionJob(
        plan, source, CancellationToken(), ctdb=snapshot(source)
    ).run()
    assert result.phase == JobPhase.COMPLETED, result.failure
    assert result.ctdb[0].status == VerificationStatus.VERIFIED


def test_test_only_ctdb_has_no_audio_files(
    tmp_path: Path,
) -> None:
    source = drive()
    plan = make_plan(
        source.info,
        source.layout,
        [1, 2],
        {},
        tmp_path,
        ExtractionSettings(use_ctdb=True),
        operation=ExtractionOperation.TEST,
    )
    result = ExtractionJob(
        plan, source, CancellationToken(), ctdb=snapshot(source)
    ).run()
    assert result.phase == JobPhase.COMPLETED
    assert result.ctdb[0].status == VerificationStatus.VERIFIED
    assert not result.outputs
    assert result.directory
    assert not list(result.directory.rglob("*.pcm")) and not list(
        result.directory.rglob("*.wav")
    )


def test_malformed_local_data_does_not_turn_into_an_audio_mismatch(
    tmp_path: Path,
) -> None:
    source = drive()
    path = tmp_path / "ctdb.xml"
    path.write_bytes(b"not XML")
    plan = make_plan(
        source.info,
        source.layout,
        [1, 2],
        {},
        tmp_path,
        ExtractionSettings(use_ctdb=True),
        ctdb_file=path,
    )
    result = ExtractionJob(plan, source, CancellationToken()).run()
    assert result.phase == JobPhase.COMPLETED
    assert result.ctdb[0].status == VerificationStatus.UNAVAILABLE
    assert result.outputs
