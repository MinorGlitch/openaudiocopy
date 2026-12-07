"""Scheduling changes when reading stops, never the accepted PCM samples."""

import hashlib
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from typing import cast

import pytest
from support.builders import plan_for
from support.copy_passes import PCM, drive_for_test
from support.encoding import decode
from support.read_policy import RecordedWaitsControl
from support.scripted_drive import ScriptedBackend, ScriptedConnection

from openaudiocopy.core.control import CancellationToken, JobCancelled, ReadClock
from openaudiocopy.core.devices import ReadBlock, ReadSession
from openaudiocopy.core.jobs.control import ExtractionControl, TrackReadAborted
from openaudiocopy.core.jobs.model import JobPhase, PassStatus, TrackStatus
from openaudiocopy.core.jobs.progress import ExtractionProgress
from openaudiocopy.core.jobs.runner import ExtractionJob
from openaudiocopy.core.jobs.scheduling import ReadingSchedule
from openaudiocopy.core.models.drive_speed import SpeedSettings
from openaudiocopy.core.models.encoding import OutputPreset
from openaudiocopy.core.models.operation import ExtractionOperation, ReadPass
from openaudiocopy.core.models.output import OutputMode
from openaudiocopy.core.models.read_policy import ReadPolicy
from openaudiocopy.core.models.recovery import ReadMode
from openaudiocopy.core.models.units import SectorAddress, SectorCount
from openaudiocopy.core.planning.plan import (
    ExtractionPlan,
    ExtractionSettings,
    make_plan,
)
from openaudiocopy.devices.hardware import HardwareService
from openaudiocopy.devices.hardware.interfaces import AudioTransfer
from openaudiocopy.devices.virtual import FaultKind, MemoryPcm, ReadFault, VirtualDrive
from openaudiocopy.persistence.records import RecordCodec


@pytest.mark.parametrize("mode", list(ReadMode))
@pytest.mark.parametrize("fault", [FaultKind.READ_ERROR, FaultKind.SHORT_READ])
def test_skip_error_leaves_no_partial_output_and_reads_later_track(
    tmp_path: Path,
    mode: ReadMode,
    fault: FaultKind,
) -> None:
    drive = drive_for_test(faults=(ReadFault(1, fault),))
    plan = make_plan(
        drive.info,
        drive.layout,
        [1, 2],
        {},
        tmp_path,
        ExtractionSettings(
            read_mode=mode,
            use_accuraterip=False,
            policy=ReadPolicy(skip_errors=True),
        ),
        operation=ExtractionOperation.TEST_COPY,
    )
    result = ExtractionJob(plan, drive, ExtractionControl()).run()
    assert result.phase == JobPhase.COMPLETED, result.failure
    skipped, completed = result.tracks
    assert skipped.status == TrackStatus.SKIPPED
    assert all(p.status == PassStatus.SKIPPED for p in skipped.passes)
    assert not skipped.output
    assert completed.status == TrackStatus.WRITTEN
    assert completed.digest is not None
    expected = PCM[plan.tracks[1].audio.output.start * 4 :]
    assert completed.digest.sha256 == hashlib.sha256(expected).hexdigest()
    assert len(result.outputs) == 1
    assert any("Read or sync error" in warning for warning in result.warnings)
    assert result.directory is not None
    assert not list(result.directory.rglob("*.pcm"))


def test_media_change_remains_fatal_when_skip_error_is_selected(tmp_path: Path) -> None:
    drive = drive_for_test(faults=(ReadFault(1, FaultKind.MEDIA_CHANGE),))
    plan = plan_for(
        drive, [1, 2], tmp_path, ExtractionSettings(policy=ReadPolicy(skip_errors=True))
    )
    result = ExtractionJob(plan, drive, ExtractionControl()).run()
    assert result.phase == JobPhase.FAILED
    assert result.tracks[0].status == TrackStatus.FAILED
    assert result.tracks[1].status == TrackStatus.NOT_STARTED
    assert not result.outputs


def test_skip_policy_does_not_turn_optional_spin_up_failure_into_track_abort(
    tmp_path: Path,
) -> None:
    drive = drive_for_test(faults=(ReadFault(1, FaultKind.READ_ERROR),))
    plan = plan_for(
        drive,
        [1, 2],
        tmp_path,
        ExtractionSettings(
            speed=SpeedSettings(spin_up=True),
            policy=ReadPolicy(skip_errors=True),
            use_accuraterip=False,
        ),
    )
    result = ExtractionJob(plan, drive, ExtractionControl()).run()
    assert result.phase == JobPhase.COMPLETED, result.failure
    assert all(track.status == TrackStatus.WRITTEN for track in result.tracks)
    assert len(result.outputs) == 2
    assert result.drive_control.spin_up is not None
    assert not result.drive_control.spin_up.completed


# The scripted drive's four-sector commands are too short for Fast mode.
@pytest.mark.parametrize("mode", [mode for mode in ReadMode if mode != ReadMode.FAST])
@pytest.mark.parametrize("excess", [False, True])
def test_hardware_audio_shortage_is_skippable_but_oversize_remains_fatal(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    mode: ReadMode,
    excess: bool,
) -> None:
    backend = ScriptedBackend()
    token = ExtractionControl()
    drive = HardwareService(backend).load(backend.info.identifier, token)
    drive = drive.with_layout(
        replace(
            drive.layout,
            tracks=tuple(
                replace(track, pregap_known=True, indices_complete=True)
                for track in drive.layout.tracks
            ),
        )
    )
    original = ScriptedConnection.read_audio

    def read_audio(
        connection: ScriptedConnection,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
        *,
        bypass_cache: bool,
        c2: bool,
    ) -> AudioTransfer:
        result = original(
            connection, start, count, cancel, bypass_cache=bypass_cache, c2=c2
        )
        if backend.reads != 1:
            return result
        data = result.data + bytes(4) if excess else result.data[:-4]
        return replace(result, data=data)

    monkeypatch.setattr(ScriptedConnection, "read_audio", read_audio)
    plan = plan_for(
        drive,
        [1, 2],
        tmp_path,
        ExtractionSettings(
            read_mode=mode,
            use_accuraterip=False,
            policy=ReadPolicy(skip_errors=True),
        ),
    )
    result = ExtractionJob(plan, drive, token).run()
    if excess:
        assert result.phase == JobPhase.FAILED
        assert result.tracks[0].status == TrackStatus.FAILED
        assert result.tracks[1].status == TrackStatus.NOT_STARTED
        assert not result.outputs
    else:
        assert result.phase == JobPhase.COMPLETED, result.failure
        assert result.tracks[0].status == TrackStatus.SKIPPED
        assert result.tracks[1].status == TrackStatus.WRITTEN
        assert result.tracks[1].digest is not None
        assert (
            result.tracks[1].digest.sha256
            == hashlib.sha256(backend.raw[4 * 2352 :]).hexdigest()
        )


@pytest.mark.parametrize("mode", [OutputMode.IMAGE, OutputMode.INDICES])
def test_connected_outputs_never_publish_partial_images_or_index_sets(
    tmp_path: Path,
    mode: OutputMode,
) -> None:
    drive = drive_for_test(faults=(ReadFault(1, FaultKind.READ_ERROR),))
    plan = make_plan(
        drive.info,
        drive.layout,
        [1, 2],
        {},
        tmp_path,
        ExtractionSettings(policy=ReadPolicy(skip_errors=True)),
        output_mode=mode,
    )
    result = ExtractionJob(plan, drive, ExtractionControl()).run()
    assert result.phase == JobPhase.COMPLETED, result.failure
    assert result.tracks[0].status == TrackStatus.SKIPPED
    if mode == OutputMode.IMAGE:
        assert not result.outputs
        assert all(track.status == TrackStatus.SKIPPED for track in result.tracks)
    else:
        assert all(1 not in output.track_numbers for output in result.outputs)
        assert result.tracks[1].status == TrackStatus.WRITTEN


def test_deadline_is_checked_inside_a_device_wait_and_keeps_skip_local() -> None:
    token = RecordedWaitsControl()
    schedule = ReadingSchedule(
        ReadPolicy(duration_multiplier=1), clock=ReadClock(lambda: token.now)
    )
    cancel = schedule.begin_pass(token, 44100)
    with (
        token.track_pass(1, ReadPass.COPY),
        pytest.raises(TrackReadAborted, match="duration limit"),
    ):
        cancel.wait(2)
    schedule.finish_pass()
    assert 1 <= token.now <= 1.06
    assert not token.cancelled
    next_pass = schedule.begin_pass(token, 44100)
    next_pass.wait(0.5)
    schedule.finish_pass()


def test_pass_without_a_duration_multiplier_has_no_deadline() -> None:
    token = RecordedWaitsControl()
    schedule = ReadingSchedule(
        ReadPolicy(cooling_interval_seconds=1, cooling_duration_seconds=3),
        clock=ReadClock(lambda: token.now),
    )
    control = schedule.begin_pass(token, 44100)
    token.now += 100_000
    control.check()
    schedule.finish_pass()
    assert not token.cancelled


def test_pass_limit_counts_reading_time_against_the_duration_multiplier() -> None:
    token = RecordedWaitsControl()
    schedule = ReadingSchedule(
        ReadPolicy(duration_multiplier=200), clock=ReadClock(lambda: token.now)
    )
    control = schedule.begin_pass(token, 44100)
    token.now = 200
    control.check()
    token.now = 201
    with pytest.raises(TrackReadAborted):
        control.check()
    assert not token.cancelled
    schedule.finish_pass()


def test_cooling_counts_read_time_across_passes_and_excludes_its_own_rest() -> None:
    token = RecordedWaitsControl()
    messages = []
    schedule = ReadingSchedule(
        ReadPolicy(
            duration_multiplier=2,
            cooling_interval_seconds=1,
            cooling_duration_seconds=3,
        ),
        messages.append,
        clock=ReadClock(lambda: token.now),
    )
    cancel = schedule.begin_pass(token, 44100)
    token.now += 0.75
    schedule.finish_pass()
    token.now += 100  # Publication/encoding between passes is not read time.
    cancel = schedule.begin_pass(token, 44100)
    token.now += 0.3
    schedule.before_read(cancel)
    assert messages == ["Cooling drive for 0.05 minutes"]
    assert schedule.cooling_seconds == pytest.approx(3)
    cancel.check()  # Scheduled cooling does not trigger a slow-read timeout.
    token.now += 0.7
    schedule.before_read(cancel)
    assert len(messages) == 1
    schedule.finish_pass()


def test_cooling_is_cancellable_and_does_not_issue_another_read() -> None:
    token = RecordedWaitsControl()
    schedule = ReadingSchedule(
        ReadPolicy(cooling_interval_seconds=1, cooling_duration_seconds=60),
        clock=ReadClock(lambda: token.now),
    )
    cancel = schedule.begin_pass(token, 44100)
    token.now = 2
    token.cancel_wait = True
    with pytest.raises(JobCancelled):
        schedule.before_read(cancel)
    schedule.finish_pass()
    assert token.cancelled


def test_virtual_extraction_cools_between_commands_without_changing_audio(
    tmp_path: Path,
) -> None:
    drive = VirtualDrive(
        drive_for_test().layout,
        MemoryPcm(PCM),
        read_latency=0.02,
    )
    token = RecordedWaitsControl()
    plan = plan_for(
        drive,
        [1, 2],
        tmp_path,
        ExtractionSettings(
            read_sectors=SectorCount(1),
            use_accuraterip=False,
            policy=ReadPolicy(
                duration_multiplier=3,
                cooling_interval_seconds=0.05,
                cooling_duration_seconds=0.2,
            ),
        ),
    )
    messages = []
    result = ExtractionJob(
        plan,
        drive,
        token,
        ExtractionProgress(plan, lambda update: messages.append(update.message)),
        read_clock=ReadClock(lambda: token.now),
    ).run()

    assert result.phase == JobPhase.COMPLETED, result.failure
    assert all(track.status == TrackStatus.WRITTEN for track in result.tracks)
    assert sum(message.startswith("Cooling drive") for message in messages) == 2
    assert token.now == pytest.approx(0.16 + 2 * 0.2)
    for track, planned in zip(result.tracks, plan.tracks, strict=True):
        assert track.digest is not None
        expected = PCM[planned.audio.output.start * 4 : planned.audio.output.end * 4]
        assert track.digest.sha256 == hashlib.sha256(expected).hexdigest()


def test_timed_virtual_extraction_skips_only_expired_track(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    drive = drive_for_test()
    token = RecordedWaitsControl()
    original = drive.open

    class TimedSession:
        def __init__(self, source: ReadSession) -> None:
            self.source = source
            self.layout = source.layout

        def read(
            self,
            start: SectorAddress,
            count: SectorCount,
            cancel: CancellationToken,
            *,
            bypass_cache: bool = False,
            c2: bool = False,
        ) -> ReadBlock:
            token.now += 0.04 if start < 4 else 0.001
            return self.source.read(
                start, count, cancel, bypass_cache=bypass_cache, c2=c2
            )

    @contextmanager
    def open_drive(
        media_id: str, *, cancel: CancellationToken | None = None
    ) -> Iterator[ReadSession]:
        with original(media_id, cancel=cancel) as source:
            yield TimedSession(source)

    monkeypatch.setattr(drive, "open", open_drive)
    plan = plan_for(
        drive,
        [1, 2],
        tmp_path,
        ExtractionSettings(
            read_sectors=SectorCount(1),
            use_accuraterip=False,
            policy=ReadPolicy(duration_multiplier=1),
        ),
    )
    result = ExtractionJob(
        plan, drive, token, read_clock=ReadClock(lambda: token.now)
    ).run()
    assert result.phase == JobPhase.COMPLETED, result.failure
    assert result.tracks[0].status == TrackStatus.SKIPPED
    assert result.tracks[1].status == TrackStatus.WRITTEN
    assert len(result.outputs) == 1
    assert any("duration limit" in message for message in result.warnings)


def test_typed_policy_roundtrips_in_saved_extraction_records(tmp_path: Path) -> None:
    drive = drive_for_test()
    plan = plan_for(drive, [1], tmp_path)
    policy = ReadPolicy(True, 5, 60, 15)
    plan = replace(plan, settings=replace(plan.settings, policy=policy))
    codec = RecordCodec(ExtractionPlan)
    restored = codec.decode(codec.encode(plan), ExtractionPlan)
    assert restored.settings.policy == policy
    assert isinstance(restored.settings.policy, ReadPolicy)


@pytest.mark.parametrize(
    "values",
    [
        {"duration_multiplier": 0},
        {"skip_errors": "yes"},
        {"cooling_interval_seconds": 60},
        {"cooling_duration_seconds": -1},
        {"cooling_interval_seconds": float("inf"), "cooling_duration_seconds": 1},
    ],
)
def test_policy_rejects_invalid_limits(values: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        cast(Callable[..., ReadPolicy], ReadPolicy)(**values)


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
