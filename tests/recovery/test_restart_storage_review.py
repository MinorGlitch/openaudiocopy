"""Independent storage and interrupted-resume regressions."""

import subprocess
import sys
from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import replace
from pathlib import Path

import pytest
from core.test_secure_reader import LOW, PCM, drive

from openaudiocopy.application.extraction_tasks.model import ExtractionTask
from openaudiocopy.application.extraction_tasks.service import ExtractionTasks
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import ReadSession
from openaudiocopy.core.extraction.saved_audio import SavedReadStatus
from openaudiocopy.core.jobs.model import JobPhase, JobProgress, JobResult
from openaudiocopy.core.models.operation import ReadPass
from openaudiocopy.core.models.recovery import ReadMode, RecoveryPhase, RecoveryStatus
from openaudiocopy.core.models.units import SectorAddress, SectorCount
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.devices.virtual import (
    FaultKind,
    MemoryPcm,
    ReadFault,
    VirtualDrive,
)
from openaudiocopy.outputs.saved_audio import SavedAudioStore


class ProcessStopped(BaseException):
    pass


def interrupted_job(root: Path, point: str = "observed") -> str:
    root.mkdir()
    child = subprocess.run(
        [
            sys.executable,
            str(Path(__file__).with_name("restart_child.py")),
            str(root),
            point,
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert child.returncode == 23, child.stdout + child.stderr
    return (root / "id").read_text()


def finish(root: Path, identifier: str) -> JobResult:
    tasks = ExtractionTasks(root / "state")
    try:
        result = tasks.resume(identifier, drive(), CancellationToken(), lambda _: None)
        assert result.phase == JobPhase.COMPLETED, result.failure
        return result
    finally:
        tasks.close()


def test_second_restart_before_reading_keeps_prior_measurements(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    control_root = tmp_path / "control"
    control_id = interrupted_job(control_root)
    control = finish(control_root, control_id)

    root = tmp_path / "twice"
    identifier = interrupted_job(root)
    tasks = ExtractionTasks(root / "state")
    try:
        original = tasks.store.load(identifier)
        assert original.current is not None
        assert original.current.tracks[0].passes[0].read_commands == 2

        def stop(*_args: object, **_kwargs: object) -> JobResult:
            raise ProcessStopped

        monkeypatch.setattr(tasks, "_run", stop)
        with pytest.raises(ProcessStopped):
            tasks.resume(identifier, drive(), CancellationToken(), lambda _: None)
        checkpoint = tasks.store.load(identifier)
        assert checkpoint.current is None and checkpoint.previous is not None
        assert checkpoint.previous.tracks[0].passes[0].read_commands == 2
    finally:
        tasks.close()

    resumed = finish(root, identifier)
    assert tuple(p.read_commands for p in resumed.tracks[0].passes) == tuple(
        p.read_commands for p in control.tracks[0].passes
    )
    assert tuple(p.recovery.attempts for p in resumed.tracks[0].passes) == tuple(
        p.recovery.attempts for p in control.tracks[0].passes
    )


@pytest.mark.parametrize("created", ("folder", "file"))
def test_restart_after_pcm_creation_before_index_commit(
    tmp_path: Path, created: str
) -> None:
    child = subprocess.run(
        [
            sys.executable,
            "-c",
            """
import os
import runpy
import sys
from openaudiocopy.outputs.saved_audio import SavedAudioStore

create = SavedAudioStore.create
def interrupted_create(cls, plan, directory):
    if sys.argv[-1] == "folder":
        (directory / f".recovery-{plan.job_id}").mkdir()
    else:
        create(plan, directory)
    os._exit(23)

SavedAudioStore.create = classmethod(interrupted_create)
script = sys.argv.pop(1)
runpy.run_path(script, run_name="__main__")
""",
            str(Path(__file__).with_name("restart_child.py")),
            str(tmp_path),
            created,
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert child.returncode == 23, child.stdout + child.stderr
    identifier = (tmp_path / "id").read_text()
    tasks = ExtractionTasks(tmp_path / "state")
    try:
        task = tasks.store.load(identifier)
        assert task.saved is None
        assert tuple(task.working.glob(".recovery-*"))
        if created == "file":
            assert tuple(task.working.glob(".recovery-*/audio.pcm"))
    finally:
        tasks.close()

    finish(tmp_path, identifier)


@pytest.mark.parametrize("mutation", ("same_size", "replaced", "missing"))
def test_changed_saved_pcm_is_refused_without_deleting_resume_state(
    tmp_path: Path, mutation: str
) -> None:
    root = tmp_path / "job"
    identifier = interrupted_job(root, "accepted")
    tasks = ExtractionTasks(root / "state")
    try:
        task = tasks.store.load(identifier)
        assert task.saved is not None
        path = task.saved.path
        original = path.read_bytes()
        if mutation == "same_size":
            offset = task.saved.blocks[0].offset
            changed = (
                original[:offset]
                + bytes([original[offset] ^ 1])
                + original[offset + 1 :]
            )
            path.write_bytes(changed)
        elif mutation == "replaced":
            replacement = path.with_suffix(".replacement")
            replacement.write_bytes(original)
            replacement.replace(path)
        else:
            path.unlink()

        before = set(task.working.rglob("*"))
        with pytest.raises((ValueError, OSError)):
            tasks.resume(identifier, drive(), CancellationToken(), lambda _: None)
        assert set(task.working.rglob("*")) == before
        assert tasks.store.load(identifier) == task
        assert not task.plan.output_directory.exists()
    finally:
        tasks.close()


def test_different_audio_with_identical_toc_is_refused(tmp_path: Path) -> None:
    root = tmp_path / "job"
    identifier = interrupted_job(root, "accepted")
    original = drive()
    changed = bytearray(PCM)
    changed[30] ^= 1
    replacement = VirtualDrive(original.layout, MemoryPcm(bytes(changed)))
    tasks = ExtractionTasks(root / "state")
    try:
        task = tasks.store.load(identifier)
        before = set(task.working.rglob("*"))
        with pytest.raises(ValueError, match="audio differs"):
            tasks.resume(identifier, replacement, CancellationToken(), lambda _: None)
        assert set(task.working.rglob("*")) == before
        assert tasks.store.load(identifier) == task
        assert not task.plan.output_directory.exists()
    finally:
        tasks.close()


def test_repeated_restarts_do_not_reset_retry_budget(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = drive(
        tuple(ReadFault(number, FaultKind.C2_ERROR) for number in range(1, 65))
    )
    damaged_open = source.open
    identity_source = drive()
    sessions = 0

    def open_session(
        media_id: str, *, cancel: CancellationToken | None = None
    ) -> AbstractContextManager[ReadSession]:
        nonlocal sessions
        sessions += 1
        # Resume must genuinely identify the disc through C2 reads. Keep those
        # intervening sessions readable, then restore damage for extraction so
        # this test measures persisted retry quotas rather than identity failure.
        if sessions % 2 == 0:
            return identity_source.open(media_id, cancel=cancel)
        return damaged_open(media_id, cancel=cancel)

    monkeypatch.setattr(source, "open", open_session)
    output = tmp_path / "outputs"
    output.mkdir()
    plan = make_plan(
        source.info,
        source.layout,
        [1],
        {},
        output,
        ExtractionSettings(
            read_mode=ReadMode.SECURE,
            secure=replace(LOW, use_c2=True),
        ),
    )

    for attempt in range(3):
        tasks = ExtractionTasks(tmp_path / "state")
        cancel = CancellationToken()

        if attempt < 2:
            save = tasks.store.save

            def stop(
                task: ExtractionTask,
                target: int = (attempt + 1) * 4,
                cancel: CancellationToken = cancel,
                save: Callable[[ExtractionTask], None] = save,
            ) -> None:
                save(task)
                if task.saved and any(
                    len(read.observations) == target for read in task.saved.attempts
                ):
                    cancel.cancel()

            monkeypatch.setattr(tasks.store, "save", stop)

        try:
            if attempt == 0:
                result = tasks.start(plan, source, cancel, lambda _: None)
            else:
                result = tasks.resume(plan.job_id, source, cancel, lambda _: None)
            if attempt < 2:
                assert result.phase == JobPhase.CANCELLED, result.failure
            else:
                assert result.phase == JobPhase.FAILED
                # Both unresolved boundary blocks still exhaust sixteen reads.
                # The other three obtain six clean copies in nine varied reads;
                # C2 marks the payload only when it begins at the command edge.
                assert result.tracks[0].passes[0].read_commands == 2 * 16 + 3 * 9
                assert result.tracks[0].passes[0].recovery.attempts == 2 * 16 + 3 * 9
                assert result.saved_audio is not None
                assert tuple(
                    pending.source.start for pending in result.saved_audio.attempts
                ) == (0, 588)
                assert all(
                    pending.attempts == 16 for pending in result.saved_audio.attempts
                )
                saved = SavedAudioStore(result.saved_audio).reading(ReadPass.COPY, 1)
                assert (
                    saved.accepted(
                        SectorAddress(2), SectorCount(10), CancellationToken()
                    )
                    == PCM[2 * 2352 :]
                )
                assert not result.outputs
        finally:
            tasks.close()

    assert sessions == 5


def test_cancel_after_final_recovery_read_retains_accepted_audio(
    tmp_path: Path,
) -> None:
    source = drive((ReadFault(1, FaultKind.READ_ERROR),))
    output = tmp_path / "outputs"
    output.mkdir()
    plan = make_plan(
        source.info,
        source.layout,
        [1],
        {},
        output,
        ExtractionSettings(read_mode=ReadMode.SECURE, secure=LOW),
    )
    token = CancellationToken()

    def stop(event: JobProgress) -> None:
        if event.recovery and event.recovery.phase is RecoveryPhase.RECOVERED:
            token.cancel()

    tasks = ExtractionTasks(tmp_path / "state")
    try:
        result = tasks.start(plan, source, token, stop)
        assert result.phase == JobPhase.CANCELLED
        assert result.saved_audio is not None
        assert not result.saved_audio.attempts
        assert len(result.saved_audio.blocks) == 1
        assert result.saved_audio.blocks[0].status == SavedReadStatus.ACCEPTED
        saved = SavedAudioStore(result.saved_audio).reading(ReadPass.COPY, 1)
        assert (
            saved.accepted(SectorAddress(0), SectorCount(1), CancellationToken())
            == PCM[:2352]
        )
        assert result.tracks[0].passes[0].recovery.status == RecoveryStatus.INCOMPLETE
    finally:
        tasks.close()

    tasks = ExtractionTasks(tmp_path / "state")
    try:
        result = tasks.resume(plan.job_id, drive(), CancellationToken(), lambda _: None)
        assert result.phase == JobPhase.COMPLETED, result.failure
        # One failed command plus six clean originals complete the full recovery
        # check early. Four untouched blocks still require two reads each.
        assert result.tracks[0].passes[0].read_commands == 15
        assert result.tracks[0].passes[0].recovery.attempts == 15
        assert tasks.store.load(plan.job_id).saved is None
        assert tasks.store._db.execute(
            "SELECT count(*) FROM audio_records WHERE job=?", (plan.job_id,)
        ).fetchone() == (0,)
    finally:
        tasks.close()
