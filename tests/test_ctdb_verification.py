"""Independent CTDB integration probes using only generated local database_snapshot."""

from pathlib import Path

import pytest
from support.builders import plan_for
from support.ctdb import drive, pcm, response
from support.extraction_jobs import run_extraction
from support.http import ScriptedTransport
from support.indexed_disc import interval

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import JobPhase, JobProgress, TrackStatus
from openaudiocopy.core.models.catalog import CatalogSettings
from openaudiocopy.core.models.operation import ExtractionOperation, ReadPass
from openaudiocopy.core.models.output import OutputMode
from openaudiocopy.core.models.units import SampleFrameCount, SampleFramePosition
from openaudiocopy.core.models.verification import VerificationStatus
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.core.verification.ctdb.disc import disc_geometry
from openaudiocopy.core.verification.ctdb.model import CTDBSnapshot
from openaudiocopy.core.verification.ctdb.records import parse_database
from openaudiocopy.core.verification.lookup import LookupStatus
from openaudiocopy.devices.virtual import VirtualDrive
from openaudiocopy.external.cache import ResponseCache
from openaudiocopy.external.ctdb.provider import CTDBProvider
from openaudiocopy.external.http import Request, Response
from openaudiocopy.external.resources import FetchMode, ResourceClient
from openaudiocopy.outputs.logfile import read_report


def database_snapshot(source: VirtualDrive) -> CTDBSnapshot:
    disc = disc_geometry(source.layout)
    return CTDBSnapshot(
        disc=disc,
        status=LookupStatus.AVAILABLE,
        detail="Independent integration fixture",
        database=parse_database(response(), disc),
    )


class PassAudio:
    def __init__(self, altered: ReadPass) -> None:
        self.original = pcm(83)
        altered_pcm = bytearray(self.original)
        altered_pcm[30 * 588 * 4] ^= 1
        self.changed = bytes(altered_pcm)
        self.altered = altered
        self.current = ReadPass.TEST

    def read(self, start: SampleFramePosition, count: SampleFrameCount) -> bytes:
        data = self.changed if self.current == self.altered else self.original
        return data[start * 4 : (start + count) * 4]

    def progress(self, event: JobProgress) -> None:
        if event.phase == JobPhase.TESTING:
            self.current = ReadPass.TEST
        elif event.phase == JobPhase.READING:
            self.current = ReadPass.COPY


@pytest.mark.parametrize("altered", list(ReadPass))
@pytest.mark.parametrize("output_mode", list(OutputMode))
def test_ctdb_test_and_copy_results_cannot_cross_between_passes(
    tmp_path: Path, altered: ReadPass, output_mode: OutputMode
) -> None:
    audio = PassAudio(altered)
    source = VirtualDrive(drive().layout, audio)
    plan = make_plan(
        source.info,
        source.layout,
        [1, 2],
        {},
        tmp_path,
        ExtractionSettings(use_accuraterip=False, use_ctdb=True),
        operation=ExtractionOperation.TEST_COPY,
        output_mode=output_mode,
        catalog=CatalogSettings(0, 9999, 0, 0)
        if output_mode == OutputMode.CATALOG
        else None,
        selection=interval(0, source.layout.lead_out)
        if output_mode == OutputMode.RANGE
        else None,
    )

    result = run_extraction(
        plan,
        source,
        CancellationToken(),
        audio.progress,
        ctdb=database_snapshot(source),
    )

    assert result.phase == JobPhase.COMPLETED, result.failure
    by_pass = {entry.kind: entry for entry in result.ctdb}
    assert by_pass[altered].status == VerificationStatus.MISMATCH
    assert not by_pass[altered].matches
    other = ReadPass.COPY if altered == ReadPass.TEST else ReadPass.TEST
    assert by_pass[other].status == VerificationStatus.VERIFIED


def test_ctdb_verification_does_not_hide_a_later_audio_write_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = drive()
    plan = make_plan(
        source.info,
        source.layout,
        [1, 2],
        {},
        tmp_path,
        ExtractionSettings(use_accuraterip=False, use_ctdb=True),
        operation=ExtractionOperation.TEST_COPY,
        output_mode=OutputMode.IMAGE,
    )

    def fail_write(*args: object, **kwargs: object) -> None:
        raise OSError("Synthetic output failure after both completed reads")

    monkeypatch.setattr("openaudiocopy.outputs.audio.write_wave", fail_write)
    result = run_extraction(
        plan, source, CancellationToken(), ctdb=database_snapshot(source)
    )

    # The file write error is reported in the image's block, not as a job
    # failure, and the completed reads keep their CTDB results.
    assert result.phase == JobPhase.COMPLETED
    assert result.failure is None
    assert not result.outputs
    assert result.output_errors
    assert any(track.status == TrackStatus.FAILED for track in result.tracks)
    assert len(result.ctdb) == 2
    assert all(item.status == VerificationStatus.VERIFIED for item in result.ctdb)
    assert result.log_path
    log = read_report(result.log_path)
    assert "\n     File write error\n" in log
    assert "There were errors" in log
    assert "Synthetic output failure" in log
    assert "\n---- CUETools DB verification\n" in log


@pytest.mark.parametrize(
    ("http", "expected"),
    [
        (Response(404, b""), VerificationStatus.ABSENT),
        (Response(503, b""), VerificationStatus.UNAVAILABLE),
        (Response(200, b"invalid XML"), VerificationStatus.UNAVAILABLE),
        (
            Response(200, b'<ctdb xmlns="http://db.cuetools.net/ns/mmd-1.0#"/>'),
            VerificationStatus.ABSENT,
        ),
    ],
)
def test_service_failures_never_become_audio_mismatches(
    tmp_path: Path, http: Response, expected: VerificationStatus
) -> None:
    source = drive()
    plan = plan_for(
        source,
        [1, 2],
        tmp_path,
        ExtractionSettings(use_accuraterip=False, use_ctdb=True),
    )
    transport = ScriptedTransport(http)
    provider = CTDBProvider(
        ResourceClient(transport, ResponseCache(tmp_path / "cache.sqlite"))
    )

    result = run_extraction(
        plan,
        source,
        CancellationToken(),
        lambda _: None,
        provider=None,
        mode=FetchMode.ONLINE,
        ctdb_provider=provider,
    )

    assert result.phase == JobPhase.COMPLETED, result.failure
    assert result.ctdb[0].status == expected
    assert result.ctdb[0].crc32 is not None
    assert len(result.outputs) == 2
    assert len(transport.requests) == 1


def test_cancellation_during_ctdb_lookup_never_starts_audio(
    tmp_path: Path,
) -> None:
    def cancel_then_answer(request: Request, cancel: CancellationToken) -> Response:
        cancel.cancel()
        return Response(200, response())

    source = drive()
    plan = plan_for(
        source,
        [1, 2],
        tmp_path,
        ExtractionSettings(use_accuraterip=False, use_ctdb=True),
    )
    provider = CTDBProvider(
        ResourceClient(
            ScriptedTransport(cancel_then_answer),
            ResponseCache(tmp_path / "cache.sqlite"),
        )
    )
    events: list[JobProgress] = []

    result = run_extraction(
        plan,
        source,
        CancellationToken(),
        events.append,
        provider=None,
        mode=FetchMode.ONLINE,
        ctdb_provider=provider,
    )

    assert result.phase == JobPhase.CANCELLED
    assert not result.outputs
    assert not any(event.phase == JobPhase.READING for event in events)
    assert not result.directory


def test_image_pregap_audio_is_not_part_of_the_ctdb_program(tmp_path: Path) -> None:
    source = drive(1)
    disc = disc_geometry(source.layout)
    snapshot = CTDBSnapshot(
        disc=disc,
        status=LookupStatus.AVAILABLE,
        detail="Original-algorithm pregap fixture",
        database=parse_database(response(1), disc),
    )
    plan = make_plan(
        source.info,
        source.layout,
        [1, 2],
        {},
        tmp_path,
        ExtractionSettings(use_accuraterip=False, use_ctdb=True),
        operation=ExtractionOperation.TEST_COPY,
        output_mode=OutputMode.IMAGE,
    )

    result = run_extraction(plan, source, CancellationToken(), ctdb=snapshot)

    assert result.phase == JobPhase.COMPLETED, result.failure
    assert all(item.status == VerificationStatus.VERIFIED for item in result.ctdb)
    assert result.outputs[0].digest.frames == 83 * 588
    assert all(item.disc_id == disc.identifier for item in result.ctdb)
