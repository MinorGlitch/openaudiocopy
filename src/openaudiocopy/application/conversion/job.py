"""Admit a frozen file batch to the ordinary output queue and observe its results."""

from collections.abc import Callable

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.encoding.model import TERMINAL, AudioFileInput, EncodingStatus
from openaudiocopy.encoding.queue import EncodingQueue
from openaudiocopy.encoding.sources import validate_input
from openaudiocopy.encoding.store import BatchRecord

from .model import ConversionPlan, ConversionProgress, ConversionResult


def run_conversion(
    plan: ConversionPlan,
    queue: EncodingQueue,
    cancel: CancellationToken,
    progress: Callable[[ConversionProgress], None] = lambda _: None,
) -> ConversionResult:
    cancel.check()
    for request in plan.requests:
        assert isinstance(request.artifact, AudioFileInput)
        validate_input(request.artifact, cancel)
    plan.directory.mkdir()
    ids = ()
    error = ""
    try:
        # File inputs and every consumer become durable together, before decoding.
        batch = BatchRecord(
            identifier=plan.identifier,
            directory=plan.directory,
            expected_files=tuple(
                dict.fromkeys(r.source_filename or "" for r in plan.requests)
            ),
            cues=(),
            producer_finished=True,
        )
        ids = queue.submit(plan.requests, cancel, deferred=True, batch=batch)
        queue.start_pending(ids)
        while True:
            cancel.check()
            tasks = queue.snapshots(ids)
            done = sum(
                t.status == EncodingStatus.COMPLETE and not t.error for t in tasks
            )
            active = next((t for t in tasks if t.status not in TERMINAL), None)
            if active is None:
                progress(
                    ConversionProgress("Finishing conversion", "", done, len(tasks))
                )
                break

            total = active.request.artifact.digest.frames
            if active.status == EncodingStatus.ENCODING and not active.done_frames:
                # External codecs need not provide a trustworthy frame counter.
                total = 0
            progress(
                ConversionProgress(
                    stage=(
                        f"{active.status.value} · {done} of {len(tasks)} files complete"
                    ),
                    filename=active.request.artifact.path.name,
                    done=active.done_frames,
                    total=total,
                )
            )
            cancel.wait(0.1)
    except JobCancelled:
        queue.cancel(ids)
    except Exception as failure:
        error = str(failure)
        queue.cancel(ids)
    finally:
        tasks = queue.wait(ids, CancellationToken())
        queue.producer_finished(plan.identifier)
    if cancel.cancelled:
        status = "Cancelled"
    elif error or any(t.status != EncodingStatus.COMPLETE or t.error for t in tasks):
        status = "Failed"
        error = error or "; ".join(
            t.error or t.status.value
            for t in tasks
            if t.error or t.status != EncodingStatus.COMPLETE
        )
    else:
        status = "Completed"
    return ConversionResult(status, plan.directory, tasks, error)
