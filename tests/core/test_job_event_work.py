"""Independent work-accounting matrix through real extraction jobs."""

from collections import Counter
from pathlib import Path

import pytest
from support.copy_passes import drive_for_test
from support.extraction_jobs import run_extraction

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import TERMINAL_PHASES, JobPhase
from openaudiocopy.core.models.encoding import OutputPreset
from openaudiocopy.core.models.normalization import NormalizationSettings
from openaudiocopy.core.models.operation import ExtractionOperation
from openaudiocopy.core.models.output import OutputMode
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan


@pytest.mark.parametrize("operation", list(ExtractionOperation))
@pytest.mark.parametrize("mode", [OutputMode.TRACKS, OutputMode.IMAGE])
@pytest.mark.parametrize("deferred", [False, True])
def test_successful_work_and_completion_counts(
    tmp_path: Path, operation: ExtractionOperation, mode: OutputMode, deferred: bool
) -> None:
    _check(tmp_path, operation, mode, deferred)


@pytest.mark.parametrize("keep_wave", [False, True])
@pytest.mark.parametrize("deferred", [False, True])
def test_encoding_work_and_completion_counts(
    tmp_path: Path, keep_wave: bool, deferred: bool
) -> None:
    _check(
        tmp_path,
        ExtractionOperation.TEST_COPY,
        OutputMode.TRACKS,
        deferred,
        encodings=(OutputPreset(identifier="archive"),),
        keep_wave=keep_wave,
    )


def _check(
    tmp_path: Path,
    operation: ExtractionOperation,
    mode: OutputMode,
    deferred: bool,
    *,
    encodings: tuple[OutputPreset, ...] = (),
    keep_wave: bool = False,
) -> None:
    source = drive_for_test()
    plan = make_plan(
        source.info,
        source.layout,
        [1, 2],
        {},
        tmp_path,
        ExtractionSettings(use_accuraterip=False),
        operation=operation,
        output_mode=mode,
        normalization=NormalizationSettings(enabled=deferred),
        encodings=encodings,
        keep_wave=keep_wave,
    )
    events = []
    result = run_extraction(
        plan, source, CancellationToken(), events.append, clock=lambda: 0.0
    )

    assert result.phase == JobPhase.COMPLETED
    assert events[-1].work_done == plan.total_work
    assert all(0 <= event.work_done <= plan.total_work for event in events)
    assert [event.work_done for event in events] == sorted(
        event.work_done for event in events
    )
    assert [event.sequence for event in events] == list(range(1, len(events) + 1))
    assert sum(event.phase in TERMINAL_PHASES for event in events) == 1
    completions = [event for event in events if event.track_result is not None]
    assert Counter(event.track_number for event in completions) == {
        1: len(operation.passes),
        2: len(operation.passes),
    }
    assert all(event.track_done == event.track_total for event in completions)
    assert all(event.recovery is None for event in completions)
