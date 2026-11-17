"""Read-policy failures cannot publish incomplete connected output files."""

from pathlib import Path

import pytest
from core.test_test_copy import PCM, drive_for_test
from encoding.helpers import decode

from openaudiocopy.core.jobs.control import ExtractionControl
from openaudiocopy.core.jobs.model import JobPhase, PassStatus, TrackStatus
from openaudiocopy.core.jobs.progress import ExtractionProgress
from openaudiocopy.core.jobs.runner import ExtractionJob
from openaudiocopy.core.models.encoding import OutputPreset
from openaudiocopy.core.models.operation import ExtractionOperation, ReadPass
from openaudiocopy.core.models.output import OutputMode
from openaudiocopy.core.models.read_policy import ReadPolicy
from openaudiocopy.core.models.units import SectorCount
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.devices.virtual import FaultKind, ReadFault


@pytest.mark.parametrize("compressed", [False, True])
@pytest.mark.parametrize(
    "operation", [ExtractionOperation.COPY, ExtractionOperation.TEST_COPY]
)
def test_error_after_first_image_track_discards_whole_file(
    tmp_path: Path, compressed: bool, operation: ExtractionOperation
) -> None:
    drive = drive_for_test(faults=(ReadFault(5, FaultKind.READ_ERROR),))
    plan = make_plan(
        drive.info,
        drive.layout,
        [1, 2],
        {},
        tmp_path,
        ExtractionSettings(
            read_sectors=SectorCount(1),
            use_accuraterip=False,
            policy=ReadPolicy(skip_errors=True),
        ),
        operation=operation,
        output_mode=OutputMode.IMAGE,
        encodings=(OutputPreset(),) if compressed else (),
    )
    events = []

    result = ExtractionJob(
        plan, drive, ExtractionControl(), ExtractionProgress(plan, events.append)
    ).run()

    assert result.phase == JobPhase.COMPLETED, result.failure
    first_pass = operation.passes[0]
    first = result.tracks[0].pass_result(first_pass)
    second = result.tracks[1].pass_result(first_pass)
    assert first is not None and first.status == PassStatus.COMPLETE
    assert second is not None and second.status == PassStatus.SKIPPED
    assert all(track.status == TrackStatus.SKIPPED for track in result.tracks)
    if operation == ExtractionOperation.TEST_COPY:
        for track in result.tracks:
            copied = track.pass_result(ReadPass.COPY)
            assert copied is not None and copied.status == PassStatus.SKIPPED
    assert not result.outputs and not result.cue_sheets
    assert not result.retained_audio
    assert not list(tmp_path.rglob("*.pcm"))
    assert [event.work_done for event in events] == sorted(
        event.work_done for event in events
    )
    assert events[-1].work_done == events[-1].work_total


def test_skipped_compressed_track_does_not_block_later_independent_output(
    tmp_path: Path,
) -> None:
    drive = drive_for_test(faults=(ReadFault(1, FaultKind.READ_ERROR),))
    plan = make_plan(
        drive.info,
        drive.layout,
        [1, 2],
        {},
        tmp_path,
        ExtractionSettings(
            use_accuraterip=False,
            policy=ReadPolicy(skip_errors=True),
        ),
        encodings=(OutputPreset(),),
        create_cue=True,
    )

    result = ExtractionJob(plan, drive, ExtractionControl()).run()

    assert result.phase == JobPhase.COMPLETED, result.failure
    assert result.tracks[0].status == TrackStatus.SKIPPED
    assert result.tracks[1].status == TrackStatus.WRITTEN
    assert len(result.outputs) == 1
    assert (
        decode(result.outputs[0].path) == PCM[plan.tracks[1].audio.output.start * 4 :]
    )
    assert not result.cue_sheets and not result.retained_audio
    assert not list(tmp_path.rglob("*.pcm"))
