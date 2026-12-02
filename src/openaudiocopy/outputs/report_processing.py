"""Measured peak facts in EAC's result order; exact gain stays in the manifest."""

from openaudiocopy.core.jobs.model import FilePassResult, JobResult, PassStatus

from .report_files import incomplete_source, selected_pass


def peak_lines(job: JobResult, passes: tuple[FilePassResult, ...]) -> list[str]:
    result = selected_pass(job, passes)
    if result is None or result.status != PassStatus.COMPLETE or not result.processing:
        return []
    tenths = result.processing.source_peak * 1000 // 32767
    return [f"     Peak level {tenths // 10}.{tenths % 10} %"]


def peak_notes(job: JobResult, passes: tuple[FilePassResult, ...]) -> list[str]:
    result = selected_pass(job, passes)
    if result is None or result.status != PassStatus.COMPLETE or not result.processing:
        return []
    if incomplete_source(job, result):
        return ["Peak measured from delivered audio; source coverage is incomplete"]
    return []


def trim_lines(result: FilePassResult) -> list[str]:
    if result.processing is None or not result.file.processing.trim_silence:
        return []
    trim = result.processing.trim
    return [
        f"{result.kind.value}: Removed {trim.leading_frames // 588} leading and "
        f"{trim.trailing_frames // 588} trailing silent sectors",
        f"{result.kind.value}: {trim.frames} output stereo sample frames",
    ]
