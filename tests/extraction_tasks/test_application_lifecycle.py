"""Application completion describes published files, including after restart."""

from pathlib import Path
from typing import Never

import pytest
from support.builders import plan_for
from support.copy_passes import drive_for_test
from support.extraction_jobs import run_extraction
from support.outputs import image_drive

from openaudiocopy.application.disc_codes import CodePreparation
from openaudiocopy.application.extraction_tasks.model import TaskStatus
from openaudiocopy.application.extraction_tasks.service import ExtractionTasks
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import TERMINAL_PHASES, JobPhase, JobProgress
from openaudiocopy.core.models.encoding import OutputPreset
from openaudiocopy.core.models.output import CueMetadataSettings
from openaudiocopy.core.models.playlist import PlaylistSettings
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.encoding.flac import FlacAdapter
from openaudiocopy.encoding.publication import Publications
from openaudiocopy.external.resources import FetchMode
from openaudiocopy.outputs.logfile import read_report
from openaudiocopy.outputs.report import result_text


def test_terminal_event_follows_publication_and_preserves_preparation_notices(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = drive_for_test()
    plan = make_plan(
        source.info,
        source.layout,
        [1],
        {},
        tmp_path,
        ExtractionSettings(use_accuraterip=False, use_ctdb=False),
        create_cue=True,
        cue_metadata=CueMetadataSettings(read_codes=True),
    )
    notice = "Disc identifiers could not be read"
    monkeypatch.setattr(
        "openaudiocopy.application.extraction_tasks.service.prepare_disc_codes",
        lambda *_: CodePreparation(plan, (notice,)),
    )
    events = []
    publication_seen = []

    def observe(event: JobProgress) -> None:
        events.append(event)
        if event.phase in TERMINAL_PHASES:
            publication_seen.append(
                (
                    (plan.output_directory / plan.output.files[0].filename).is_file(),
                    (plan.output_directory / plan.manifest_filename).is_file(),
                )
            )

    result = run_extraction(
        plan,
        source,
        CancellationToken(),
        observe,
        provider=None,
        mode=FetchMode.OFFLINE,
    )
    assert publication_seen == [(True, True)]
    assert notice in result.warnings
    assert result.log_path is not None
    assert notice in read_report(result.log_path)
    assert read_report(result.log_path) == result_text(result)
    assert [event.sequence for event in events] == list(range(1, len(events) + 1))
    assert [e.phase for e in events if e.phase in TERMINAL_PHASES] == [result.phase]


def test_failed_publication_emits_failure_and_resume_publishes_the_same_reads(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = drive_for_test()
    plan = plan_for(source, [1], tmp_path)
    tasks = ExtractionTasks(tmp_path / "state")
    events = []
    try:
        finish = tasks._journal.finish
        with monkeypatch.context() as patch:

            def unavailable(*_args: object) -> None:
                raise OSError("Destination temporarily unavailable")

            patch.setattr(tasks._journal, "finish", unavailable)
            failed = tasks.start(plan, source, CancellationToken(), events.append)
        assert failed.phase == JobPhase.FAILED and not failed.outputs
        assert [e.phase for e in events if e.phase in TERMINAL_PHASES] == [
            JobPhase.FAILED
        ]
        pending = tasks.store.load(plan.job_id)
        assert pending.status == TaskStatus.PUBLISHING
        assert pending.current is not None
        commands = pending.current.tracks[0].passes[0].read_commands
        assert tasks._journal.finish == finish

        events.clear()
        result = tasks.resume(plan.job_id, CancellationToken(), events.append)
        assert result.phase == JobPhase.COMPLETED
        assert result.tracks[0].passes[0].read_commands == commands
        assert result.outputs and all(
            output.path.is_file() for output in result.outputs
        )
        assert [e.phase for e in events if e.phase in TERMINAL_PHASES] == [
            JobPhase.COMPLETED
        ]
        assert tasks.store.load(plan.job_id).status == TaskStatus.COMPLETE
    finally:
        tasks.close()


@pytest.mark.parametrize("observer", ["raises", "reenters"])
def test_application_observer_cannot_restart_or_change_operation(
    tmp_path: Path,
    observer: str,
) -> None:
    source = drive_for_test()
    plan = make_plan(
        source.info,
        source.layout,
        [1],
        {},
        tmp_path,
        create_cue=True,
        cue_metadata=CueMetadataSettings(read_codes=True),
    )
    tasks = ExtractionTasks(tmp_path / "state")
    events = []

    def observe(event: JobProgress) -> None:
        events.append(event)
        if observer == "raises":
            raise ValueError("Observer failed")
        tasks.start(plan, source, CancellationToken(), observe)

    try:
        result = tasks.start(plan, source, CancellationToken(), observe)
        assert result.phase == JobPhase.COMPLETED
        assert len(result.outputs) == 1 and result.outputs[0].path.is_file()
        assert [e.phase for e in events if e.phase in TERMINAL_PHASES] == [result.phase]
    finally:
        tasks.close()


@pytest.mark.parametrize("failure", ["encoder", "cue"])
def test_restarted_encoding_finishes_publication(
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
        # What is finished waits in the working folder until all of it is.
        assert not [p for p in plan.output_directory.iterdir() if p.is_file()]
        finished = {
            output.path.name: output.path.read_bytes() for output in failed.outputs
        }
    finally:
        tasks.close()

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
        completed = tasks.resume(plan.job_id, CancellationToken(), observe)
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
        published = {
            output.path.name: output.path.read_bytes() for output in completed.outputs
        }
        assert all(published[name] == data for name, data in finished.items())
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
        stored = tasks.store.load(plan.job_id)
        assert not stored.encoding_pending and not stored.can_finish
        with pytest.raises(ValueError, match="extract the disc again"):
            tasks.resume(plan.job_id, CancellationToken(), lambda _: None)
        assert tasks.store.load(plan.job_id) == stored
    finally:
        tasks.close()


def test_missing_wave_playlist_is_not_encoding_ready(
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
        # Finishing only the encoding would publish a set without its WAV playlist.
        stored = tasks.store.load(plan.job_id)
        assert not stored.encoding_pending and not stored.can_finish
        with pytest.raises(ValueError, match="extract the disc again"):
            tasks.resume(plan.job_id, CancellationToken(), lambda _: None)
        assert tasks.store.load(plan.job_id) == stored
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
        refused = tasks.resume(plan.job_id, CancellationToken(), events.append)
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


def test_failed_publication_after_encoding_resume_stays_pending(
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
            failed = tasks.resume(plan.job_id, CancellationToken(), lambda _: None)
        assert failed.phase == JobPhase.FAILED
        pending = tasks.store.load(plan.job_id)
        assert pending.status == TaskStatus.PUBLISHING
        # The stopped run published nothing; this is the first publication.
        assert pending.result is None
        assert pending.publication_result is not None
        assert pending.publication_result.phase == JobPhase.COMPLETED

        complete = tasks.resume(plan.job_id, CancellationToken(), lambda _: None)
        assert complete.phase == JobPhase.COMPLETED, complete.failure
        assert complete.outputs and all(
            item.path.is_file() for item in complete.outputs
        )
        assert tasks.store.load(plan.job_id).publication_result is None
    finally:
        tasks.close()
