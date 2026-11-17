"""Encoder retries belong to the extraction that publishes their outputs."""

from pathlib import Path
from typing import Never

import pytest
from outputs.helpers import image_drive

from openaudiocopy.application.extraction_tasks.model import TaskStatus
from openaudiocopy.application.extraction_tasks.service import ExtractionTasks
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import TERMINAL_PHASES, JobPhase, JobProgress
from openaudiocopy.core.models.encoding import OutputPreset
from openaudiocopy.core.models.playlist import PlaylistSettings
from openaudiocopy.core.planning.plan import make_plan
from openaudiocopy.encoding.flac import FlacAdapter
from openaudiocopy.encoding.publication import Publications
from openaudiocopy.external.resources import FetchMode


@pytest.mark.parametrize("failure", ["encoder", "cue"])
def test_restarted_encoding_finishes_publication_without_opening_drive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    drive = image_drive()
    plan = make_plan(
        drive.info,
        drive.layout,
        [1, 2],
        {},
        tmp_path,
        encodings=(OutputPreset(),),
        create_cue=True,
    )
    catalog = tmp_path / "state"
    tasks = ExtractionTasks(catalog)
    finish = Publications.finish

    def fail_cue(
        self: Publications, identifier: str, cancel: CancellationToken
    ) -> tuple[Path, ...]:
        if identifier.startswith("cue:"):
            raise OSError("CUE storage temporarily unavailable")
        return finish(self, identifier, cancel)

    try:
        with monkeypatch.context() as patch:
            if failure == "encoder":

                def unavailable(*_args: object, **_kwargs: object) -> Never:
                    raise OSError("Encoder temporarily unavailable")

                patch.setattr(FlacAdapter, "encode", unavailable)
            else:
                patch.setattr(Publications, "finish", fail_cue)
            failed = tasks.start(plan, drive, CancellationToken(), lambda _: None)
        assert failed.phase == JobPhase.FAILED
        assert failed.encoding_tasks
        assert failed.retained_audio
        assert all(path.is_file() for path in failed.retained_audio)
        original_passes = tuple(track.passes for track in failed.tracks)
        already_published = {
            output.path: output.path.read_bytes() for output in failed.outputs
        }
    finally:
        tasks.close()

    class NoDriveReads:
        info = drive.info
        layout = drive.layout

        def open(self, *_args: object, **_kwargs: object) -> Never:
            pytest.fail("Encoding Resume must not open the optical drive")

    events = []
    committed_at_completion = []

    def observe(event: JobProgress) -> None:
        events.append(event)
        if event.phase == JobPhase.COMPLETED:
            committed_at_completion.append(
                (plan.output_directory / plan.manifest_filename).is_file()
                and bool(list(plan.output_directory.rglob("*.flac")))
                and bool(list(plan.output_directory.rglob("*.cue")))
            )

    tasks = ExtractionTasks(catalog)
    try:
        completed = tasks.resume(
            plan.job_id, NoDriveReads(), CancellationToken(), observe
        )
        assert completed.phase == JobPhase.COMPLETED, completed.failure
        assert committed_at_completion == [True]
        assert tuple(track.passes for track in completed.tracks) == original_passes
        assert completed.outputs and all(
            output.path.is_file() for output in completed.outputs
        )
        assert completed.cue_sheets and all(
            path.is_file() for path in completed.cue_sheets
        )
        assert not completed.encoding_tasks and not completed.retained_audio
        assert all(
            path.read_bytes() == data for path, data in already_published.items()
        )
        assert [event.phase for event in events if event.phase in TERMINAL_PHASES] == [
            JobPhase.COMPLETED
        ]
    finally:
        tasks.close()


def test_completed_reads_do_not_make_an_unsubmitted_output_encoding_ready(
    tmp_path: Path,
) -> None:
    drive = image_drive()
    plan = make_plan(
        drive.info,
        drive.layout,
        [1, 2],
        {},
        tmp_path,
        encodings=(OutputPreset(),),
    )
    token = CancellationToken()

    def stop_after_reads(event: JobProgress) -> None:
        if (
            event.phase == JobPhase.READING
            and event.track_number == 2
            and event.track_result is not None
        ):
            token.cancel()

    tasks = ExtractionTasks(tmp_path / "state")
    try:
        stopped = tasks.start(plan, drive, token, stop_after_reads)
        assert stopped.phase == JobPhase.CANCELLED
        assert len(stopped.encoding_tasks) == 1
        assert not tasks.store.load(plan.job_id).encoding_pending
        resumed = tasks.resume(plan.job_id, drive, CancellationToken(), lambda _: None)
        assert resumed.phase == JobPhase.COMPLETED, resumed.failure
        assert {output.track_numbers for output in resumed.outputs} == {(1,), (2,)}
        assert all(output.path.is_file() for output in resumed.outputs)
    finally:
        tasks.close()


def test_encoding_resume_does_not_lose_failed_wave_playlist(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    drive = image_drive()
    plan = make_plan(
        drive.info,
        drive.layout,
        [1, 2],
        {},
        tmp_path,
        encodings=(OutputPreset(),),
        keep_wave=True,
        playlist=PlaylistSettings(enabled=True),
    )
    tasks = ExtractionTasks(tmp_path / "state")
    try:
        with monkeypatch.context() as patch:

            def unavailable(*_args: object, **_kwargs: object) -> Never:
                raise OSError("Playlist storage temporarily unavailable")

            patch.setattr(
                "openaudiocopy.core.jobs.runner.publish_wave_playlist", unavailable
            )
            failed = tasks.start(plan, drive, CancellationToken(), lambda _: None)
        assert failed.phase == JobPhase.FAILED
        assert len(failed.playlists) == 1
        with pytest.raises(ValueError, match="Insert the disc"):
            tasks.resume(plan.job_id, None, CancellationToken(), lambda _: None)
        resumed = tasks.resume(plan.job_id, drive, CancellationToken(), lambda _: None)
        assert resumed.phase == JobPhase.COMPLETED, resumed.failure
        assert len(resumed.playlists) == 2
        playlist_audio = [path.read_text() for path in resumed.playlists]
        assert any(".wav" in content for content in playlist_audio)
        assert any(".flac" in content for content in playlist_audio)
    finally:
        tasks.close()


def test_encoding_resume_refuses_changed_retained_pcm(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    drive = image_drive()
    plan = make_plan(
        drive.info,
        drive.layout,
        [1],
        {},
        tmp_path,
        encodings=(OutputPreset(),),
    )
    tasks = ExtractionTasks(tmp_path / "state")
    try:
        with monkeypatch.context() as patch:

            def unavailable(*_args: object, **_kwargs: object) -> Never:
                raise OSError("Encoder temporarily unavailable")

            patch.setattr(FlacAdapter, "encode", unavailable)
            failed = tasks.start(plan, drive, CancellationToken(), lambda _: None)
        assert failed.phase == JobPhase.FAILED
        retained = failed.retained_audio[0]
        with retained.open("r+b") as stream:
            original = stream.read(1)
            stream.seek(0)
            stream.write(bytes((original[0] ^ 1,)))

        events = []
        refused = tasks.resume(plan.job_id, None, CancellationToken(), events.append)
        assert refused.phase == JobPhase.FAILED
        assert not refused.outputs
        assert not list(plan.output_directory.rglob("*.flac"))
        assert retained.is_file()
        assert tasks.store.load(plan.job_id).working.is_dir()
        assert all(event.phase != JobPhase.COMPLETED for event in events)
        assert tuple(track.passes for track in refused.tracks) == tuple(
            track.passes for track in failed.tracks
        )
    finally:
        tasks.close()


def test_database_recovery_cannot_replace_pending_publication(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    drive = image_drive()
    plan = make_plan(
        drive.info,
        drive.layout,
        [1],
        {},
        tmp_path,
        encodings=(OutputPreset(),),
    )
    tasks = ExtractionTasks(tmp_path / "state")

    def unavailable(*_args: object, **_kwargs: object) -> Never:
        raise OSError("Temporarily unavailable")

    try:
        with monkeypatch.context() as patch:
            patch.setattr(FlacAdapter, "encode", unavailable)
            first = tasks.start(plan, drive, CancellationToken(), lambda _: None)
        assert first.phase == JobPhase.FAILED
        with monkeypatch.context() as patch:
            patch.setattr(tasks._journal, "finish", unavailable)
            failed = tasks.resume(
                plan.job_id, None, CancellationToken(), lambda _: None
            )
        assert failed.phase == JobPhase.FAILED
        pending = tasks.store.load(plan.job_id)
        assert pending.status == TaskStatus.PUBLISHING
        assert pending.result == first
        assert pending.publication_result is not None
        assert pending.publication_result.phase == JobPhase.COMPLETED

        with pytest.raises(ValueError, match="pending extraction"):
            tasks.recover(
                plan.job_id,
                drive,
                CancellationToken(),
                lambda _: None,
                accuraterip=None,
                ctdb=None,
                mode=FetchMode.OFFLINE,
            )
        assert tasks.store.load(plan.job_id) == pending
        complete = tasks.resume(plan.job_id, None, CancellationToken(), lambda _: None)
        assert complete.phase == JobPhase.COMPLETED, complete.failure
        assert complete.outputs and all(
            item.path.is_file() for item in complete.outputs
        )
        assert tasks.store.load(plan.job_id).publication_result is None
    finally:
        tasks.close()
