"""EAC measurement fields backed by native timing and acquisition work."""

import math

from openaudiocopy.core.jobs.model import FilePassResult, JobResult, PassStatus
from openaudiocopy.core.models.output import OutputMode
from openaudiocopy.core.models.recovery import ReadMode

from .report_files import incomplete_source, selected_pass


def measurement_lines(job: JobResult, passes: tuple[FilePassResult, ...]) -> list[str]:
    result = selected_pass(job, passes)
    if result is None or result.status != PassStatus.COMPLETE:
        return []

    metrics = result.measurements
    duration = metrics.duration_seconds
    lines = []
    if duration > 0 and math.isfinite(duration):
        tenths = math.floor(result.file.frames * 10 / (44100 * duration))
        lines.append(f"     Extraction speed {tenths // 10}.{tenths % 10} X")

    details = job.details
    if (
        details is not None
        and details.settings.read_mode == ReadMode.SECURE
        and not incomplete_source(job, result)
        and (quality := metrics.quality_tenths) is not None
    ):
        scope = "Track"
        if details.output_mode in (OutputMode.IMAGE, OutputMode.RANGE):
            scope = "Range"
        lines.append(f"     {scope} quality {quality // 10}.{quality % 10} %")

    return lines
