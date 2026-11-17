"""Application completion describes published files, including after restart."""

from pathlib import Path

import pytest
from core.test_test_copy import drive_for_test

from openaudiocopy.application.disc_codes import CodePreparation
from openaudiocopy.application.extraction import extract
from openaudiocopy.application.extraction_tasks.model import TaskStatus
from openaudiocopy.application.extraction_tasks.service import ExtractionTasks
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import TERMINAL_PHASES, JobPhase, JobProgress
from openaudiocopy.core.models.output import CueMetadataSettings
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.devices.virtual import FaultKind, ReadFault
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

    result = extract(
        plan, source, CancellationToken(), observe, None, FetchMode.OFFLINE
    )
    assert publication_seen == [(True, True)]
    assert notice in result.warnings
    assert result.log_path is not None
    assert notice in read_report(result.log_path)
    assert read_report(result.log_path) == result_text(result)
    assert [event.sequence for event in events] == list(range(1, len(events) + 1))
    assert [e.phase for e in events if e.phase in TERMINAL_PHASES] == [result.phase]


def test_failed_publication_emits_failure_and_restart_needs_no_drive_reads(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = drive_for_test()
    plan = make_plan(source.info, source.layout, [1], {}, tmp_path)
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
        assert pending.current is not None and pending.saved is not None
        commands = pending.current.tracks[0].passes[0].read_commands
        assert tasks._journal.finish == finish

        events.clear()
        unreadable = drive_for_test(faults=(ReadFault(1, FaultKind.READ_ERROR),))
        result = tasks.resume(
            plan.job_id, unreadable, CancellationToken(), events.append
        )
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
