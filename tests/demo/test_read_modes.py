"""EAC's Fast and Paranoid modes on the virtual drive without accurate stream.

Expected audio comes from the clean album, never from what the job read.
"""

import wave
from pathlib import Path

from support.extraction_jobs import run_extraction

from openaudiocopy.application.layout import discover_drive_layout
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import JobPhase, JobResult
from openaudiocopy.core.models.operation import ExtractionOperation
from openaudiocopy.core.models.recovery import (
    ReadMode,
    RecoveryQuality,
    SecureSettings,
)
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
from openaudiocopy.outputs.logfile import read_report
from openaudiocopy.ui.reading_settings import paranoid_settings

ALBUM = album_by_key("quick")
CLEAN_AUDIO = AlbumPcm(ALBUM.layout)


def extract(
    tmp_path: Path, mode: ReadMode, secure: SecureSettings | None = None
) -> tuple[ExtractionPlan, JobResult]:
    workspace = open_workspace(
        tmp_path / "workspace", ALBUM, Scenario.NO_ACCURATE_STREAM
    )
    token = CancellationToken()
    drive = workspace.drive.with_layout(
        discover_drive_layout(workspace.drive, token).layout
    )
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
            secure=secure or SecureSettings(),
            use_accuraterip=False,
        ),
        operation=ExtractionOperation.COPY,
    )
    result = run_extraction(plan, drive, token, lambda _: None)
    assert result.phase == JobPhase.COMPLETED, result.failure
    return plan, result


def delivered(result: JobResult, filename: str) -> bytes:
    output = next(item for item in result.outputs if item.path.name == filename)
    with wave.open(str(output.path), "rb") as stream:
        return stream.readframes(stream.getnframes())


def log_text(result: JobResult) -> str:
    assert result.log_path is not None
    return read_report(result.log_path)


def test_fast_mode_lines_each_read_up_with_the_audio_before_it(
    tmp_path: Path,
) -> None:
    plan, result = extract(tmp_path, ReadMode.FAST)

    # Each track's first read has nothing before it to be lined up with, so
    # the track as a whole may lie where that read began. Within it, every
    # later read continues the audio exactly: no seam where the drive began
    # a command early or late. Shifted that way, the last frames lie beyond
    # the readable audio, so they are left out of the comparison.
    edge = max(abs(shift) for shift in START_SHIFT_FRAMES)
    for file in plan.output.files:
        audio = delivered(result, file.filename)
        frames = len(audio) // FRAME_BYTES - edge
        span = file.spans[0].source
        assert any(
            audio[: frames * FRAME_BYTES]
            == CLEAN_AUDIO.read(
                SampleFramePosition(span.start + shift), SampleFrameCount(frames)
            )
            for shift in range(-edge, edge + 1)
        ), file.filename

    for track in result.tracks:
        recovery = track.passes[0].recovery
        assert not recovery.out_of_step_ranges
        # The drive began its commands away from their address, and each was
        # placed exactly, if need be at a second try.
        assert recovery.alignment is not None
        assert recovery.alignment.shifted_reads > 0

    log = log_text(result)
    assert "Read mode : Fast\n" in log
    assert "Track quality" not in log


def test_paranoid_mode_delivers_the_clean_album(tmp_path: Path) -> None:
    plan, result = extract(
        tmp_path,
        ReadMode.PARANOID,
        paranoid_settings(RecoveryQuality.LOW, disable_cache=False),
    )

    for file in plan.output.files:
        assert delivered(result, file.filename) == b"".join(
            CLEAN_AUDIO.read(span.source.start, span.source.frames)
            for span in file.spans
        )

    log = log_text(result)
    assert "Read mode : Paranoid\n" in log
    assert "Utilize accurate stream" not in log
    assert "Track quality" in log
