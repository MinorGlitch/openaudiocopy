"""Durable extraction through the ordinary virtual-drive and output paths."""

import subprocess
import sys
import wave
from pathlib import Path

import pytest
from core.test_secure_reader import LOW, PCM, drive

from openaudiocopy.application.extraction_tasks.model import TaskStatus
from openaudiocopy.application.extraction_tasks.service import ExtractionTasks
from openaudiocopy.audiofiles.source import FileSource
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import JobPhase, JobProgress
from openaudiocopy.core.models.encoding import Mp3Settings, OutputPreset
from openaudiocopy.core.models.operation import ExtractionOperation
from openaudiocopy.core.models.output import OutputMode
from openaudiocopy.core.models.playlist import PlaylistSettings
from openaudiocopy.core.models.recovery import ReadMode
from openaudiocopy.core.models.units import SampleFramePosition, SampleRange
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan


@pytest.mark.parametrize("operation", list(ExtractionOperation))
def test_durable_extraction_uses_the_normal_pipeline(
    tmp_path: Path, operation: ExtractionOperation
) -> None:
    source = drive()
    output = tmp_path / "outputs"
    output.mkdir()
    plan = make_plan(
        source.info,
        source.layout,
        [1],
        {},
        output,
        ExtractionSettings(read_mode=ReadMode.SECURE, secure=LOW),
        operation=operation,
    )
    service = ExtractionTasks(tmp_path / "state")
    try:
        result = service.start(plan, source, CancellationToken(), lambda _: None)
        assert result.phase == JobPhase.COMPLETED, result.failure
        assert not service.store.pending()
        assert not list(output.glob(".oac-extraction-*"))
        if operation.writes_audio:
            with wave.open(str(result.outputs[0].path)) as stream:
                assert stream.readframes(stream.getnframes()) == PCM
    finally:
        service.close()


def test_pending_cleanup_does_not_restore_completed_recovery_controls(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = drive()
    output = tmp_path / "outputs"
    output.mkdir()
    plan = make_plan(source.info, source.layout, [1], {}, output)
    tasks = ExtractionTasks(tmp_path / "state")

    def refuse_cleanup(*_args: object) -> None:
        raise OSError("Output volume temporarily unavailable")

    try:
        with monkeypatch.context() as patch:
            patch.setattr(tasks, "_cleanup", refuse_cleanup)
            result = tasks.start(plan, source, CancellationToken(), lambda _: None)
        assert result.phase == JobPhase.COMPLETED
        assert result.saved_audio is None
    finally:
        tasks.close()

    tasks = ExtractionTasks(tmp_path / "state")
    try:
        task = tasks.store.load(plan.job_id)
        assert task.status == TaskStatus.CLEANING and task.saved is not None
        assert task.result is not None and task.result.saved_audio is None
        finished = tasks.resume(
            plan.job_id, source, CancellationToken(), lambda _: None
        )
        assert finished.saved_audio is None
        assert not tasks.store.has_pending()
    finally:
        tasks.close()


@pytest.mark.parametrize(
    "point",
    ("issued", "observed", "accepted", "append", "publication", "linked", "cleanup"),
)
def test_forced_process_termination_preserves_resumability(
    tmp_path: Path, point: str
) -> None:
    child = subprocess.run(
        [
            sys.executable,
            str(Path(__file__).with_name("restart_child.py")),
            str(tmp_path),
            point,
        ],
        capture_output=True,
        text=True,
    )
    assert child.returncode == 23, child.stdout + child.stderr
    identifier = (tmp_path / "id").read_text()
    tasks = ExtractionTasks(tmp_path / "state")
    try:
        tasks.reconcile(CancellationToken())
        task = tasks.store.load(identifier)
        if tasks.store.pending():
            result = tasks.resume(
                identifier, drive(), CancellationToken(), lambda _: None
            )
        else:
            result = task.result
        assert result is not None
        assert result.phase == JobPhase.COMPLETED, result.failure
        assert not tasks.store.pending()
        with wave.open(str(result.outputs[0].path)) as audio:
            assert audio.readframes(audio.getnframes()) == PCM
        assert len(result.tracks[0].passes) == 2
    finally:
        tasks.close()


def test_cancel_restart_retains_test_and_copy_reads(tmp_path: Path) -> None:
    source = drive()
    output = tmp_path / "outputs"
    output.mkdir()
    plan = make_plan(
        source.info,
        source.layout,
        [1],
        {},
        output,
        ExtractionSettings(read_mode=ReadMode.SECURE, secure=LOW),
        operation=ExtractionOperation.TEST_COPY,
        playlist=PlaylistSettings(enabled=True),
    )
    service = ExtractionTasks(tmp_path / "state")
    token = CancellationToken()

    def progress(event: JobProgress) -> None:
        if (
            event.phase == JobPhase.READING
            and event.recovery
            and event.recovery.total_attempts >= 5
        ):
            token.cancel()

    try:
        previous = service.start(plan, source, token, progress)
        assert previous.phase == JobPhase.CANCELLED
        assert service.store.pending()
    finally:
        service.close()

    service = ExtractionTasks(tmp_path / "state")
    try:
        result = service.resume(
            plan.job_id, drive(), CancellationToken(), lambda _: None
        )
        assert result.phase == JobPhase.COMPLETED, result.failure
        assert not service.store.pending()
        assert len(result.tracks[0].passes) == 2
        with wave.open(str(result.outputs[0].path)) as stream:
            assert stream.readframes(stream.getnframes()) == PCM
    finally:
        service.close()


@pytest.mark.parametrize("mode", (OutputMode.TRACKS, OutputMode.IMAGE))
@pytest.mark.parametrize("read_mode", list(ReadMode))
def test_resume_uses_common_encoding_pipeline(
    tmp_path: Path, mode: OutputMode, read_mode: ReadMode
) -> None:
    source = drive()
    output = tmp_path / "outputs"
    output.mkdir()
    presets = (OutputPreset(), OutputPreset(identifier="mp3", settings=Mp3Settings()))
    plan = make_plan(
        source.info,
        source.layout,
        [1],
        {},
        output,
        ExtractionSettings(read_mode=read_mode, secure=LOW),
        encodings=presets,
        keep_wave=True,
        create_cue=True,
        output_mode=mode,
        operation=ExtractionOperation.TEST_COPY,
        playlist=PlaylistSettings(enabled=True),
    )
    tasks = ExtractionTasks(tmp_path / "state")
    token = CancellationToken()

    def stop(event: JobProgress) -> None:
        if event.phase == JobPhase.READING and event.track_done > 0:
            token.cancel()

    try:
        result = tasks.start(plan, source, token, stop)
        assert result.phase == JobPhase.CANCELLED
    finally:
        tasks.close()
    tasks = ExtractionTasks(tmp_path / "state")
    try:
        result = tasks.resume(plan.job_id, drive(), CancellationToken(), lambda _: None)
        assert result.phase == JobPhase.COMPLETED, result.failure
        assert len(result.outputs) == 3 and len(result.cue_sheets) == 3
        assert len(result.playlists) == 3
        assert set(result.playlists).isdisjoint(result.cue_sheets)
        assert all(
            path.is_relative_to(plan.output_directory) for path in result.playlists
        )
        assert all(path.exists() for path in result.playlists)
        saved = tasks.store.load(plan.job_id).result
        assert saved is not None and saved.playlists == result.playlists
        for output_file in result.outputs:
            source_file = FileSource.inspect(output_file.path)
            assert source_file.frames == len(PCM) // 4
            if output_file.path.suffix != ".mp3":
                chunks: list[bytes] = []
                source_file.stream(
                    (
                        SampleRange(
                            SampleFramePosition(0),
                            SampleFramePosition(source_file.frames),
                        ),
                    ),
                    CancellationToken(),
                    chunks.append,
                )
                assert b"".join(chunks) == PCM
            else:
                assert output_file.validation is not None
        assert not tasks.store.pending()
    finally:
        tasks.close()
