"""Library updates can be retried without repeating successful audio publication."""

from dataclasses import replace

from openaudiocopy.application.extraction_records import ExtractionRecords
from openaudiocopy.core.jobs.model import JobResult

from .model import ExtractionTask
from .store import ExtractionStore


def _write(records: ExtractionRecords, result: JobResult) -> tuple[JobResult, str]:
    try:
        records.save(result)
    except Exception as error:
        warning = f"Could not save checksum history: {error}"
        warnings = tuple(dict.fromkeys((*result.warnings, warning)))
        return replace(result, warnings=warnings), warning
    return result, ""


def prepare_history(task: ExtractionTask, store: ExtractionStore) -> ExtractionTask:
    """Record pass results before rendering the report, including write warnings."""
    if task.records is None or task.current is None:
        return task
    result, error = _write(task.records, task.current)
    task = replace(task, current=result, history_pending=bool(error), error=error)
    store.save(task)
    return task


def save_history(task: ExtractionTask, store: ExtractionStore) -> ExtractionTask:
    if not task.history_pending or task.records is None or task.result is None:
        return task

    result, error = _write(task.records, task.result)
    task = replace(task, result=result, history_pending=bool(error), error=error)

    store.save(task)
    return task
