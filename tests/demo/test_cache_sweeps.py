"""A drive that caches audio is ripped in sweeps, with almost no clearing reads.

The virtual drive's cache holds sixteen sectors. The displacement rule is the
one drive detection would save for it; the test sets it directly.
"""

import logging
import wave
from collections import Counter
from dataclasses import replace
from pathlib import Path

import pytest

from openaudiocopy.application.extraction import extract
from openaudiocopy.application.layout import discover_drive_layout
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import JobPhase
from openaudiocopy.core.models.operation import ExtractionOperation
from openaudiocopy.core.models.recovery import ReadMode, RecoveryStatus
from openaudiocopy.core.models.units import SectorCount
from openaudiocopy.core.models.verification import VerificationStatus
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.demo.audio import AlbumPcm
from openaudiocopy.demo.catalog import Scenario, album_by_key
from openaudiocopy.demo.workspace import open_workspace
from openaudiocopy.devices.hardware.capabilities import CacheMethod, CacheRule
from openaudiocopy.external.accuraterip.provider import AccurateRipProvider
from openaudiocopy.external.http import HttpxTransport
from openaudiocopy.external.resources import FetchMode

ALBUM = album_by_key("quick")
TRACKS = ALBUM.layout.tracks
ALBUM_SECTORS = sum(track.end - track.start for track in TRACKS)
EVICTION_SECTORS = SectorCount(32)


@pytest.fixture(autouse=True)
def fast_offline_virtual_drive(monkeypatch: pytest.MonkeyPatch) -> None:
    def forbidden(*_args: object, **_kwargs: object) -> None:
        pytest.fail("The virtual workspace attempted a live request")

    monkeypatch.setenv("OPENAUDIOCOPY_VIRTUAL_FAST", "1")
    monkeypatch.setattr(HttpxTransport, "send", forbidden)


def read_wave(path: Path) -> bytes:
    with wave.open(str(path), "rb") as stream:
        return stream.readframes(stream.getnframes())


@pytest.mark.parametrize(
    ("use_c2", "operation", "readings"),
    [
        (False, ExtractionOperation.COPY, 2),
        (True, ExtractionOperation.COPY, 1),
        (False, ExtractionOperation.TEST_COPY, 4),
    ],
    ids=["two reads", "one C2 read", "test and copy"],
)
def test_a_caching_drive_is_cleared_once_where_each_track_begins(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    use_c2: bool,
    operation: ExtractionOperation,
    readings: int,
) -> None:
    caplog.set_level(logging.DEBUG, logger="openaudiocopy.devices.hardware.acquisition")
    workspace = open_workspace(tmp_path / "workspace", ALBUM, Scenario.CACHED)
    token = CancellationToken()
    layout = discover_drive_layout(workspace.drive, token).layout
    drive = workspace.drive.with_layout(layout)
    assert drive.secure_settings is not None
    settings = replace(drive.secure_settings, use_c2=use_c2)
    drive = drive.with_read_features(
        CacheRule(CacheMethod.DISPLACE, EVICTION_SECTORS), settings
    )

    output = tmp_path / "output"
    output.mkdir()
    plan = make_plan(
        drive.info,
        drive.layout,
        [track.number for track in TRACKS],
        {},
        output,
        ExtractionSettings(
            read_mode=ReadMode.SECURE, secure=settings, use_accuraterip=True
        ),
        operation=operation,
    )
    caplog.clear()

    result = extract(
        plan,
        drive,
        token,
        lambda _: None,
        AccurateRipProvider(workspace.resources),
        FetchMode.OFFLINE,
    )

    assert result.phase == JobPhase.COMPLETED, result.failure
    clean = AlbumPcm(ALBUM.layout)
    for track, file in zip(result.tracks, plan.output.files, strict=True):
        assert track.accuraterip.status == VerificationStatus.VERIFIED
        assert track.recovery.status in (
            RecoveryStatus.CONSISTENT,
            RecoveryStatus.C2_CLEAN,
        )
        assert track.recovery.nonfresh_reads == 0
        delivered = next(
            item for item in result.outputs if item.path.name == file.filename
        )
        assert read_wave(delivered.path) == b"".join(
            clean.read(span.source.start, span.source.frames) for span in file.spans
        )

    sectors: Counter[str] = Counter()
    commands: Counter[str] = Counter()
    for record in caplog.records:
        if getattr(record, "read_event", None) == "returned":
            purpose = record.__dict__["read_purpose"]
            commands[purpose] += 1
            sectors[purpose] += record.__dict__["sector_count"]

    # The cache is cleared when the session starts and where each later track
    # begins, because the checksum context read just before it returned that
    # audio. Every other repeated read follows a sweep that evicted it.
    assert commands["cache"] == len(TRACKS)
    assert sectors["cache"] == len(TRACKS) * EVICTION_SECTORS
    # Each reading covers the album once, plus the two sectors every command
    # repeats and the short context reads at the track boundaries.
    assert readings * ALBUM_SECTORS < sectors["audio"] < readings * ALBUM_SECTORS * 1.12
