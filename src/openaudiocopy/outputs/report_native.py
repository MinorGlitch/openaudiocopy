"""OpenAudioCopy's own report section for facts that EAC's log has no line for.

EAC appends external report sections after "End of status report": a blank
line, four hyphens and the section name, a blank line, then the lines. The
section is covered by the log checksum. Five hyphens would end a report for
log checkers, so the section never writes a line that starts with them.
"""

from openaudiocopy.core.jobs.model import JobPhase, JobResult
from openaudiocopy.core.models.codec import ValidationKind
from openaudiocopy.core.models.encoding import CommandSettings

from .report_paths import ReportPaths

SECTION_NAME = "OpenAudioCopy"


class NativeNotes:
    """Collect native facts while the EAC-format body is written."""

    def __init__(self) -> None:
        self._settings: list[tuple[str, str]] = []
        self._general: list[str] = []
        self._items: dict[str, list[str]] = {}
        self._summary: list[str] = []
        self._closing: list[str] = []
        # Run warnings whose fact an item's lines already state.
        self.covered: set[str] = set()

    def setting(self, label: str, value: str) -> None:
        self._settings.append((label, value))

    def general(self, line: str) -> None:
        self._general.append(line)

    def item(self, heading: str, line: str) -> None:
        self._items.setdefault(heading, []).append("     " + line)

    def cover(self, warning: str) -> None:
        """Leave a run warning out: an item's lines state its fact."""
        self.covered.add(warning)

    def summary(self, lines: list[str]) -> None:
        self._summary.extend(lines)

    def closing(self, line: str) -> None:
        self._closing.append(line)

    def section(self) -> list[str]:
        groups: list[list[str]] = []
        if self._settings:
            width = max(len(label) for label, _ in self._settings)
            groups.append(
                [f"{label:<{width}} : {value}" for label, value in self._settings]
            )
        if self._general:
            groups.append(self._general)
        groups.extend([heading, *lines] for heading, lines in self._items.items())
        if self._summary:
            groups.append(self._summary)
        if self._closing:
            groups.append(self._closing)
        if not groups:
            return []

        lines = ["", f"---- {SECTION_NAME}"]
        for group in groups:
            lines += ["", *group]
        return lines


def closing_notes(job: JobResult, notes: NativeNotes) -> None:
    """Record how the run ended, and what the run left behind."""
    paths = ReportPaths.for_job(job)
    if job.failure is not None:
        notes.closing(f"Extraction failed: {failure_label(job.failure.code)}")
        notes.closing(paths.diagnostic(job.failure.message))
    elif job.phase == JobPhase.CANCELLED:
        notes.closing("Extraction cancelled")
    for error in job.output_errors:
        notes.closing(
            f"File write error: {paths.file(error.path)}: "
            + paths.diagnostic(error.message)
        )
    # Each fact is written once: a warning about one item's fact is left to
    # that item's lines. The manifest keeps every warning.
    for warning in job.warnings:
        if warning not in notes.covered:
            notes.closing(f"Warning: {paths.diagnostic(warning)}")
    for path in job.retained_audio:
        notes.closing(f"Retained source audio for encoding retry: {paths.file(path)}")
    for path in job.unappendable_logs:
        notes.closing(
            "Existing log is not UTF-16 text and was left unchanged: "
            + paths.file(path)
        )

    outputs = job.outputs
    if any(
        output.validation is not None and output.validation.deemphasis_applied
        for output in outputs
    ):
        notes.closing(
            "De-emphasis applied to corrected output copies (50/15 microseconds)."
        )
        notes.closing(
            "Test/Copy CRCs and database verification describe the original audio."
        )
    details = job.details
    if details is not None and any(
        isinstance(preset.settings, CommandSettings) for preset in details.presets
    ):
        notes.closing(
            "Command-line encoder output: only its exit code was checked; "
            "the files were not decoded."
        )
    if any(
        output.validation is not None
        and output.validation.kind == ValidationKind.LOSSY_AUDIO
        for output in outputs
    ):
        notes.closing(
            "Lossy output: Test/Copy CRCs and database verification describe "
            "the source audio before encoding."
        )


def failure_label(code: str) -> str:
    return {
        "short_read": "Missing samples",
        "too_many_samples": "Too many samples",
        "timing_problem": "Timing problem",
        "read_failed": "Read error",
        "output_io": "File write error",
        "output_integrity": "Output validation failed",
        "encoding_failed": "Encoder error",
        "encoder_unavailable": "Encoder unavailable",
        "log_failed": "Log file write error",
    }.get(code, "Extraction failed")
