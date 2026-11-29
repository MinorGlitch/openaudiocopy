"""Checkpoints share immutable source evidence without losing durable state."""

import sqlite3
from dataclasses import replace
from pathlib import Path

import pytest
from core.test_secure_reader import drive

from openaudiocopy.application.extraction_tasks.model import ExtractionTask, TaskStatus
from openaudiocopy.application.extraction_tasks.store import ExtractionStore
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.extraction.saved_audio import ReadWork
from openaudiocopy.core.jobs.model import (
    JobPhase,
    JobResult,
    PassResult,
    PassStatus,
    TrackResult,
)
from openaudiocopy.core.models.operation import ReadPass
from openaudiocopy.core.models.recovery import (
    FragmentSource,
    ReconstructedSpan,
    RecoveryReport,
)
from openaudiocopy.core.models.units import SampleFramePosition, SampleRange
from openaudiocopy.core.planning.plan import make_plan
from openaudiocopy.outputs.saved_audio import SavedAudioStore


def evidence(count: int) -> tuple[ReconstructedSpan, ...]:
    return tuple(
        ReconstructedSpan(
            source=SampleRange(
                SampleFramePosition(index), SampleFramePosition(index + 1)
            ),
            observations=tuple(
                FragmentSource(acquisition_id=read, read_start=0, word_offset=index * 2)
                for read in range(1, 7)
            ),
        )
        for index in range(count)
    )


def task_for(path: Path, spans: tuple[ReconstructedSpan, ...]) -> ExtractionTask:
    source = drive()
    plan = make_plan(source.info, source.layout, [1], {}, path)
    result = JobResult(
        job_id=plan.job_id,
        phase=JobPhase.READING,
        virtual_source=True,
        directory=path,
        tracks=(
            TrackResult(
                number=1,
                title="Source evidence",
                passes=(
                    PassResult(
                        kind=ReadPass.COPY,
                        status=PassStatus.READING,
                        recovery=RecoveryReport(reconstructed_spans=spans),
                    ),
                ),
            ),
        ),
    )
    return ExtractionTask(plan=plan, working=path, device=0, inode=0, current=result)


def assets(path: Path) -> int:
    with sqlite3.connect(path) as connection:
        return connection.execute(
            "SELECT count(*) FROM audio_records WHERE key LIKE 'Source:%'"
        ).fetchone()[0]


def test_work_checkpoints_update_only_changed_owners_and_survive_reopen(
    tmp_path: Path,
) -> None:
    path = tmp_path / "tasks.sqlite3"
    task = task_for(tmp_path, ())
    audio = SavedAudioStore.create(task.plan, tmp_path)
    reading = audio.reading(ReadPass.COPY, 1)
    cancel = CancellationToken()
    owners = tuple(
        ReadWork(
            source=SampleRange(
                SampleFramePosition(index * 588),
                SampleFramePosition((index + 1) * 588),
            ),
            attempts=1,
        )
        for index in range(8)
    )
    for owner in owners:
        reading.save_work(owner, cancel)
    task = replace(task, saved=audio.snapshot())

    store = ExtractionStore(path)
    statements: list[str] = []
    try:
        store.save(task)
        store._db.set_trace_callback(statements.append)
        store.save(task)
        assert not any("INSERT OR REPLACE INTO audio_records" in s for s in statements)

        statements.clear()
        reading.save_work(replace(owners[3], attempts=2), cancel)
        updated = replace(task, saved=audio.snapshot())
        store.save(updated)
        writes = [s for s in statements if "INSERT OR REPLACE INTO audio_records" in s]
        assert len(writes) == 1 and "SavedReadWork" in writes[0]
        loaded = store.load(task.identifier)
        assert loaded.saved is not None and updated.saved is not None
        assert set(loaded.saved.work) == set(updated.saved.work)
        assert replace(loaded.saved, work=updated.saved.work) == updated.saved
        assert replace(loaded, saved=updated.saved) == updated
    finally:
        store.close()

    reopened = ExtractionStore(path)
    try:
        assert reopened.load(task.identifier) == loaded
    finally:
        reopened.close()


def test_unchanged_and_appended_sources_are_stored_once(tmp_path: Path) -> None:
    path = tmp_path / "tasks.sqlite3"
    spans = evidence(128)
    task = task_for(tmp_path, spans)
    assert task.current is not None
    store = ExtractionStore(path)
    try:
        store.save(task)
        assert assets(path) == len(spans) + 1
        for _ in range(3):
            store.save(
                replace(task, current=replace(task.current, warnings=("Saved",)))
            )
        assert assets(path) == len(spans) + 1
        assert task.current is not None
        track = task.current.tracks[0]
        observed = track.passes[0]
        updated = replace(
            task,
            current=replace(
                task.current,
                tracks=(
                    replace(
                        track,
                        passes=(
                            replace(
                                observed,
                                recovery=replace(
                                    observed.recovery,
                                    reconstructed_spans=(*spans, evidence(129)[-1]),
                                ),
                            ),
                        ),
                    ),
                ),
            ),
        )
        store.save(updated)
        assert assets(path) == len(spans) + 2
        assert store.load(task.identifier) == updated
    finally:
        store.close()
    reopened = ExtractionStore(path)
    try:
        assert reopened.load(task.identifier) == updated
    finally:
        reopened.close()


def test_failed_checkpoint_rolls_back_source_assets_and_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "tasks.sqlite3"
    task = task_for(tmp_path, evidence(3))
    store = ExtractionStore(path)
    try:
        store.save(task)
        replacement = task_for(tmp_path, evidence(4)).current
        assert replacement is not None
        updated = replace(task, current=replace(replacement, job_id=task.identifier))
        save_source = store._save_source
        calls = 0

        def fail(identifier: str, digest: str, data: bytes, stored: set[str]) -> None:
            nonlocal calls
            added = digest not in stored
            save_source(identifier, digest, data, stored)
            calls += added
            if calls == 2:
                raise OSError("Interrupted asset publication")

        with monkeypatch.context() as patch:
            patch.setattr(store, "_save_source", fail)
            with pytest.raises(OSError, match="Interrupted"):
                store.save(updated)
        assert store.load(task.identifier) == task
        assert assets(path) == 4
        store.save(updated)
        assert store.load(task.identifier) == updated
    finally:
        store.close()


def test_tampered_source_asset_cannot_be_used_on_resume(tmp_path: Path) -> None:
    path = tmp_path / "tasks.sqlite3"
    task = task_for(tmp_path, evidence(3))
    store = ExtractionStore(path)
    try:
        store.save(task)
    finally:
        store.close()
    with sqlite3.connect(path) as connection:
        connection.execute("UPDATE audio_records SET record=? WHERE rowid=1", ("{}",))
    store = ExtractionStore(path)
    try:
        with pytest.raises(ValueError, match="Invalid saved record"):
            store.load(task.identifier)
    finally:
        store.close()


def test_source_records_follow_all_result_references_and_job_lifetimes(
    tmp_path: Path,
) -> None:
    path = tmp_path / "tasks.sqlite3"
    spans = evidence(3)
    first = task_for(tmp_path, spans)
    second = task_for(tmp_path, spans)
    store = ExtractionStore(path)
    try:
        store.save(first)
        store.save(second)
        assert assets(path) == 8
        assert store.load(first.identifier) == first
        assert store.load(second.identifier) == second
        store.remove(first.identifier)
        assert assets(path) == 4
        assert store.load(second.identifier) == second
        store.save(first)
        assert assets(path) == 8
        assert store.load(first.identifier) == first

        retained = replace(first, current=None, previous=first.current)
        store.save(retained)
        assert assets(path) == 8
        assert store.load(first.identifier) == retained
        released = replace(retained, previous=None)
        store.save(released)
        assert assets(path) == 4
        assert store.load(first.identifier) == released
        assert store.load(second.identifier) == second
    finally:
        store.close()


def test_reused_source_references_are_verified_once_per_task_load(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spans = evidence(4)
    task = task_for(tmp_path, spans)
    current = task.current
    assert current is not None
    track = current.tracks[0]
    copy = track.passes[0]
    test = replace(
        copy,
        kind=ReadPass.TEST,
        recovery=RecoveryReport(reconstructed_spans=spans[:3]),
    )
    current = replace(current, tracks=(replace(track, passes=(test, copy)),))
    task = replace(task, current=current, previous=current)
    store = ExtractionStore(tmp_path / "tasks.sqlite3")
    fetched = []
    read = store._load_asset

    def count_read(identifier: str, digest: str) -> bytes:
        fetched.append(digest)
        return read(identifier, digest)

    try:
        store.save(task)
        monkeypatch.setattr(store, "_load_asset", count_read)
        assert store.load(task.identifier) == task
        assert len(fetched) == len(set(fetched)) == len(spans) + 2

        # A later load must read and check even a previously shared source.
        with store._db:
            store._db.execute(
                "UPDATE audio_records SET record=? WHERE job=? AND key=?",
                ("{}", task.identifier, "Source:" + fetched[-1]),
            )
        with pytest.raises(ValueError, match="Invalid saved record"):
            store.load(task.identifier)
    finally:
        store.close()


def test_earlier_reports_retain_and_release_nested_source_records(
    tmp_path: Path,
) -> None:
    path = tmp_path / "tasks.sqlite3"
    task = task_for(tmp_path, evidence(3))
    previous = task.current
    assert previous is not None
    current = replace(previous, tracks=(), earlier_attempts=(previous,))
    task = replace(task, current=current, result=current)
    store = ExtractionStore(path)
    try:
        store.save(task)
        assert store.load(task.identifier) == task
        # The second checkpoint reuses the history. Its grandchildren still
        # need to survive source-record garbage collection.
        store.save(replace(task, notices=("resumed",)))
    finally:
        store.close()

    store = ExtractionStore(path)
    try:
        assert store.load(task.identifier) == replace(task, notices=("resumed",))
        complete = replace(task, status=TaskStatus.COMPLETE)
        store.save(complete)
        assert store.load(task.identifier) == complete
        assert assets(path) == 4  # Three source spans and their reference list.
        empty = replace(task, current=None, result=None)
        store.save(empty)
        assert assets(path) == 0
        store.save(task)
        assert store.load(task.identifier) == task
    finally:
        store.close()


def test_cached_earlier_report_resolves_paths_at_each_save(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    task = task_for(tmp_path, ())
    assert task.current is not None
    old = replace(task.current, directory=Path("output"))
    task = replace(task, current=replace(task.current, earlier_attempts=(old,)))
    store = ExtractionStore(tmp_path / "tasks.sqlite3")
    try:
        for name in ("one", "two"):
            cwd = tmp_path / name
            cwd.mkdir()
            monkeypatch.chdir(cwd)
            store.save(task)
            current = store.load(task.identifier).current
            assert current is not None
            assert current.earlier_attempts[0].directory == cwd / "output"
    finally:
        store.close()


def test_database_open_failure_releases_extraction_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "tasks.sqlite3"

    def fail(*args: object, **kwargs: object) -> None:
        raise sqlite3.OperationalError("connection unavailable")

    with monkeypatch.context() as patch:
        patch.setattr(sqlite3, "connect", fail)
        with pytest.raises(sqlite3.OperationalError, match="connection unavailable"):
            ExtractionStore(path)

    ExtractionStore(path).close()


def test_absolute_history_can_be_saved_when_cwd_is_unavailable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    task = task_for(tmp_path, evidence(2))
    assert task.current is not None
    task = replace(
        task, current=replace(task.current, earlier_attempts=(task.current,))
    )
    store = ExtractionStore(tmp_path / "tasks.sqlite3")

    def inaccessible(cls: type[Path]) -> Path:
        raise PermissionError("working directory inaccessible")

    try:
        monkeypatch.setattr(Path, "cwd", classmethod(inaccessible))
        store.save(task)
        assert store.load(task.identifier) == task
    finally:
        store.close()
