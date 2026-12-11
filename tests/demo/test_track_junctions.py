"""Synchronize between tracks on the virtual drive without accurate stream.

Expected audio comes from the clean album, never from what the job read.
"""

import wave
from pathlib import Path

import pytest
from support.extraction_jobs import run_extraction

from openaudiocopy.application.layout import discover_drive_layout
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import JobPhase, JobResult
from openaudiocopy.core.models.operation import ExtractionOperation
from openaudiocopy.core.models.recovery import PositionSource, ReadMode
from openaudiocopy.core.models.units import (
    FRAME_BYTES,
    SampleFrameCount,
    SampleFramePosition,
)
from openaudiocopy.core.planning.plan import (
    ExtractionPlan,
    ExtractionSettings,
    make_plan,
)
from openaudiocopy.demo.audio import AlbumPcm
from openaudiocopy.demo.catalog import Scenario, album_by_key
from openaudiocopy.demo.stream_position import START_SHIFT_FRAMES
from openaudiocopy.demo.workspace import open_workspace

ALBUM = album_by_key("quick")
CLEAN_AUDIO = AlbumPcm(ALBUM.layout)
# Tracks 3 and 6 follow the track before them without silence.
GAPLESS_TRACKS = (3, 6)
EDGE = max(abs(shift) for shift in START_SHIFT_FRAMES)


def extract(
    tmp_path: Path, mode: ReadMode, *, synchronize: bool
) -> tuple[ExtractionPlan, JobResult]:
    workspace = open_workspace(
        tmp_path / "workspace", ALBUM, Scenario.NO_ACCURATE_STREAM
    )
    token = CancellationToken()
    drive = workspace.drive.with_layout(
        discover_drive_layout(workspace.drive, token).layout
    )
    secure = drive.secure_settings
    assert secure is not None

    output = tmp_path / "output"
    output.mkdir()
    plan = make_plan(
        drive.info,
        drive.layout,
        [track.number for track in ALBUM.layout.tracks],
        {},
        output,
        ExtractionSettings(
            read_mode=mode,
            secure=secure,
            use_accuraterip=False,
            sync_track_junctions=synchronize,
        ),
        operation=ExtractionOperation.COPY,
    )
    result = run_extraction(plan, drive, token, lambda _: None)
    assert result.phase == JobPhase.COMPLETED, result.failure
    return plan, result


def shifts(plan: ExtractionPlan, result: JobResult) -> dict[int, int]:
    """Where each track's audio lies against the clean album, in frames.

    The frames that a shift moves past the readable audio are left out.
    """
    found: dict[int, int] = {}
    for number, file in zip(
        (track.number for track in ALBUM.layout.tracks),
        plan.output.files,
        strict=True,
    ):
        output = next(
            item for item in result.outputs if item.path.name == file.filename
        )
        with wave.open(str(output.path), "rb") as stream:
            audio = stream.readframes(stream.getnframes())
        frames = len(audio) // FRAME_BYTES - EDGE
        start = file.spans[0].source.start
        found[number] = next(
            shift
            for shift in range(-EDGE, EDGE + 1)
            if audio[: frames * FRAME_BYTES]
            == CLEAN_AUDIO.read(
                SampleFramePosition(start + shift), SampleFrameCount(frames)
            )
        )
    return found


def test_fast_mode_joins_a_gapless_track_to_the_track_before_it(
    tmp_path: Path,
) -> None:
    plan, result = extract(tmp_path, ReadMode.FAST, synchronize=True)

    # A track's first read lies where the drive began it. A gapless track's
    # first read is lined up with the track before it instead, so the two
    # continue each other without a pop or a gap at their junction.
    found = shifts(plan, result)
    for number in GAPLESS_TRACKS:
        assert found[number] == found[number - 1]


def test_fast_mode_without_synchronizing_places_each_track_on_its_own(
    tmp_path: Path,
) -> None:
    plan, result = extract(tmp_path, ReadMode.FAST, synchronize=False)

    # The virtual drive begins the first read of each gapless track elsewhere
    # than where the track before it ended, so the junction shows a seam.
    found = shifts(plan, result)
    for number in GAPLESS_TRACKS:
        assert found[number] != found[number - 1]


@pytest.mark.parametrize("synchronize", [True, False])
def test_secure_mode_goes_on_from_the_track_before_only_when_synchronizing(
    tmp_path: Path, synchronize: bool
) -> None:
    _plan, result = extract(tmp_path, ReadMode.SECURE, synchronize=synchronize)

    for track in result.tracks:
        alignment = track.passes[0].recovery.alignment
        assert alignment is not None
        source = alignment.synchronisations[0].source
        if synchronize and track.number in GAPLESS_TRACKS:
            assert source == PositionSource.EARLIER_AUDIO
        else:
            assert source == PositionSource.TRIAL_READS
