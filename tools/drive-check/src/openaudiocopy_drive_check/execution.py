"""Run one test and turn whatever it raises into a result for the matrix."""

import logging
import time
import traceback
from collections.abc import Callable

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode

from .context import CheckContext
from .model import DriveTest, DriveTestResult, NotSupported, Outcome, Skipped, Status

logger = logging.getLogger(__name__)

# Device answers that mean the drive or its path lacks the feature.
UNSUPPORTED_CODES = (DeviceErrorCode.UNSUPPORTED,)
# Device answers that mean there is no audio CD to test.
NO_DISC_CODES = (DeviceErrorCode.NO_MEDIA, DeviceErrorCode.NOT_AUDIO)


def outcome_of_error(error: Exception) -> Outcome:
    if isinstance(error, JobCancelled):
        return Outcome(Status.CANCELLED, "Cancelled")
    if isinstance(error, NotSupported):
        return Outcome(Status.NOT_SUPPORTED, str(error))
    if isinstance(error, Skipped):
        return Outcome(Status.SKIPPED, str(error))
    if isinstance(error, DeviceError):
        detail = f"{error} [{error.code.value}]"
        if error.code in UNSUPPORTED_CODES:
            return Outcome(Status.NOT_SUPPORTED, detail)
        if error.code in NO_DISC_CODES:
            return Outcome(Status.SKIPPED, detail)
        return Outcome(Status.FAILED, detail)
    return Outcome(Status.FAILED, f"{type(error).__name__}: {error}")


def run_test(
    test: DriveTest,
    context: CheckContext,
    cancel: CancellationToken,
    *,
    clock: Callable[[], float] = time.monotonic,
) -> DriveTestResult:
    """Run a test on the calling thread; never raises for a test's failure."""
    started = clock()
    try:
        outcome = test.run(context, cancel)
    except Exception as error:
        outcome = outcome_of_error(error)
        if outcome.status == Status.FAILED and not isinstance(error, DeviceError):
            # An unexpected exception is the tool's or the app's fault: keep
            # its traceback in the log for the report.
            context.log("".join(traceback.format_exception(error)).rstrip())
            logger.debug("Drive Check test %s failed", test.key, exc_info=error)
    return DriveTestResult(test, outcome, clock() - started)
