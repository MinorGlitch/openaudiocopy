"""The virtual drive without accurate stream, detected and read by ordinary jobs.

Expected audio comes from the clean album and expected verification from the
frozen service responses. Neither is taken from what the job read.
"""

import wave
from pathlib import Path
from typing import Any

import pytest

from openaudiocopy.application.extraction import extract
from openaudiocopy.application.layout import discover_drive_layout
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import JobPhase, JobResult, TrackStatus
from openaudiocopy.core.models.operation import ExtractionOperation, ReadPass
from openaudiocopy.core.models.recovery import (
    PositionSource,
    ReadMode,
    RecoveryStatus,
    SecureSettings,
)
from openaudiocopy.core.models.verification import VerificationStatus
from openaudiocopy.core.planning.plan import (
    ExtractionPlan,
    ExtractionSettings,
    make_plan,
)
from openaudiocopy.demo.audio import AlbumPcm
from openaudiocopy.demo.catalog import Scenario, album_by_key
from openaudiocopy.demo.stream_position import START_SHIFT_FRAMES
from openaudiocopy.demo.workspace import open_workspace
from openaudiocopy.devices.hardware.detection.model import DriveRecord, Outcome
from openaudiocopy.devices.hardware.detection.run import detect
from openaudiocopy.devices.hardware.detection.strategy import configure
from openaudiocopy.external.accuraterip.provider import AccurateRipProvider
from openaudiocopy.external.ctdb.provider import CTDBProvider
from openaudiocopy.external.http import HttpxTransport
from openaudiocopy.external.resources import FetchMode
from openaudiocopy.outputs.logfile import read_report
from openaudiocopy.outputs.manifest import manifest_document

ALBUM = album_by_key("quick")
CLEAN_AUDIO = AlbumPcm(ALBUM.layout)
TRACK_NUMBERS = [track.number for track in ALBUM.layout.tracks]
# Tracks 3 and 6 have no gap: their audio follows the track before without
# silence, so their passes go on from what that track's pass delivered.
GAPLESS_TRACKS = (3, 6)
# Tracks 1, 3 and 4 end in two seconds of silence before the next track's
# audio. Nothing delivered shows where that audio lies, so the pressing offsets
# that reach into it are not checked.
SILENT_ENDINGS = (1, 3, 4)


@pytest.fixture(autouse=True)
def fast_offline_virtual_drive(monkeypatch: pytest.MonkeyPatch) -> None:
    def forbidden(*_args: object, **_kwargs: object) -> None:
        pytest.fail("The virtual workspace attempted a live request")

    monkeypatch.setenv("OPENAUDIOCOPY_VIRTUAL_FAST", "1")
    monkeypatch.setattr(HttpxTransport, "send", forbidden)


def read_album(
    tmp_path: Path, operation: ExtractionOperation
) -> tuple[ExtractionPlan, JobResult]:
    """Extract every track with the workspace's own drive configuration."""
    workspace = open_workspace(
        tmp_path / "workspace", ALBUM, Scenario.NO_ACCURATE_STREAM
    )
    token = CancellationToken()
    layout = discover_drive_layout(workspace.drive, token).layout
    drive = workspace.drive.with_layout(layout)
    secure = drive.secure_settings
    assert secure is not None
    assert secure == SecureSettings(align_reads=True, bypass_cache=False, use_c2=False)

    output = tmp_path / "output"
    output.mkdir()
    plan = make_plan(
        drive.info,
        drive.layout,
        TRACK_NUMBERS,
        {},
        output,
        ExtractionSettings(
            read_mode=ReadMode.SECURE,
            secure=secure,
            use_accuraterip=True,
            use_ctdb=True,
        ),
        operation=operation,
    )
    result = extract(
        plan,
        drive,
        token,
        lambda _: None,
        AccurateRipProvider(workspace.resources),
        FetchMode.OFFLINE,
        ctdb_provider=CTDBProvider(workspace.resources),
    )

    assert result.phase == JobPhase.COMPLETED, result.failure
    return plan, result


def assert_files_hold_the_clean_album(plan: ExtractionPlan, result: JobResult) -> None:
    for file in plan.output.files:
        output = next(
            item for item in result.outputs if item.path.name == file.filename
        )
        with wave.open(str(output.path), "rb") as stream:
            delivered = stream.readframes(stream.getnframes())

        assert delivered == b"".join(
            CLEAN_AUDIO.read(span.source.start, span.source.frames)
            for span in file.spans
        )


@pytest.mark.parametrize(
    "operation", [ExtractionOperation.COPY, ExtractionOperation.TEST_COPY]
)
def test_shifted_commands_are_aligned_and_the_databases_confirm_the_album(
    tmp_path: Path, operation: ExtractionOperation
) -> None:
    plan, result = read_album(tmp_path, operation)

    assert_files_hold_the_clean_album(plan, result)
    assert [item.status for item in result.ctdb] == [VerificationStatus.VERIFIED] * len(
        operation.passes
    )

    for track in result.tracks:
        assert track.status == TrackStatus.WRITTEN
        assert track.accuraterip.status == VerificationStatus.VERIFIED
        # Every pass delivered the same audio, though each was aligned anew.
        assert len({reading.digest for reading in track.passes}) == 1

        for reading in track.passes:
            pressings = reading.accuraterip.pressings
            assert pressings is not None
            if track.number in SILENT_ENDINGS:
                assert pressings.checked_offsets == pressings.radius
            else:
                assert pressings.complete

            recovery = reading.recovery
            assert recovery.status == RecoveryStatus.CONSISTENT
            assert not recovery.reread_ranges
            assert not recovery.suspicious_ranges
            assert not recovery.displaced_reads
            assert recovery.read_errors == 0

            alignment = recovery.alignment
            assert alignment is not None
            # The drive's commands begin up to forty frames from their
            # address, and every one of them was placed exactly.
            assert alignment.shifted_reads > 0
            assert alignment.minimum_shift_frames == min(START_SHIFT_FRAMES)
            assert alignment.maximum_shift_frames == max(START_SHIFT_FRAMES)
            assert alignment.unmatched_reads == 0
            assert not alignment.out_of_step_ranges

            # A gapless track goes on from the track before it. Any other
            # track takes a position, which the copy of a tested track uses
            # again.
            source = alignment.synchronisations[0].source
            if track.number in GAPLESS_TRACKS:
                assert source == PositionSource.EARLIER_AUDIO
            elif reading.kind == ReadPass.COPY and len(track.passes) == 2:
                assert source == PositionSource.EARLIER_POSITION
            else:
                assert source == PositionSource.TRIAL_READS


def test_the_manifest_records_the_alignment_and_the_log_the_setting(
    tmp_path: Path,
) -> None:
    plan, result = read_album(tmp_path, ExtractionOperation.COPY)

    document: Any = manifest_document(plan, result)
    first = document["result"]["tracks"][0]["passes"][0]["recovery"]["alignment"]
    third = document["result"]["tracks"][2]["passes"][0]["recovery"]["alignment"]

    # The first track begins after the silent first pregap. Its position is
    # the mean of sixteen trial reads, which is the address itself here.
    start = first["synchronisations"][0]
    assert len(start["trial_offsets"]) == 16
    assert start["source"] == "trial_reads"
    assert start["sector"] in (
        ALBUM.layout.tracks[0].start,
        ALBUM.layout.tracks[0].start + 1,
    )
    assert first["shifted_reads"] > 0
    assert first["unmatched_reads"] == 0

    assert third["synchronisations"][0] == {
        "sector": ALBUM.layout.tracks[2].start,
        "trial_offsets": [],
        "offset_frames": 0,
        "source": "earlier_audio",
    }

    assert result.log_path is not None
    report = read_report(result.log_path)
    assert "Utilize accurate stream : No" in report
    assert "Make use of C2 pointers : No" in report
    assert "Suspicious position" not in report
    assert "No errors occurred" in report


@pytest.mark.parametrize(
    ("scenario", "accurate_stream"),
    [(Scenario.CLEAN, Outcome.YES), (Scenario.NO_ACCURATE_STREAM, Outcome.NO)],
)
def test_feature_detection_finds_whether_the_drive_has_accurate_stream(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    scenario: Scenario,
    accurate_stream: Outcome,
) -> None:
    workspace = open_workspace(tmp_path, ALBUM, scenario)
    token = CancellationToken()
    now = 0.0

    def elapsed(seconds: float) -> None:
        nonlocal now
        now += seconds

    # Simulated read times pass on a clock of their own, so that a loaded
    # machine cannot blur them.
    monkeypatch.setattr(token, "wait", elapsed)
    result = detect(workspace.drive, token, clock=lambda: now)

    # Neither drive caches audio, so no cache rule is measured. The
    # comparison reads are still separated by the window reading assumes.
    assert result.cache.caching.outcome == Outcome.INCONCLUSIVE
    assert result.cache.rule is None
    assert result.accurate_stream.outcome == accurate_stream

    configured = configure(workspace.drive, DriveRecord(result))
    assert configured.secure_settings is not None
    assert configured.secure_settings.align_reads == (accurate_stream == Outcome.NO)
