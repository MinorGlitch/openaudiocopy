"""Presentation data for extraction and verification views; no audio processing."""

from dataclasses import dataclass
from enum import StrEnum


class ExtractionPhase(StrEnum):
    QUEUED = "Queued"
    RUNNING = "Running"
    CANCELLED = "Cancelled"
    COMPLETED = "Completed"


class TrackOutcome(StrEnum):
    PREVIEW_COMPLETE = "Preview complete"
    SKIPPED = "Skipped"
    CANCELLED = "Cancelled"
    WAITING = "Not processed"


@dataclass(frozen=True)
class TrackResult:
    number: int
    title: str
    outcome: TrackOutcome
    suspicious_positions: tuple[str, ...] = ()
    verification: str = "Not run"


def result_text(results: tuple[TrackResult, ...], *, demo: bool) -> str:
    """Produce readable display text, explicitly distinguishing preview results."""
    heading = "OpenAudioCopy UI preview" if demo else "OpenAudioCopy extraction results"
    lines = [heading]

    if demo:
        lines += [
            "No audio was read or written. Checksums and AccurateRip were not run.",
            "",
        ]

    for result in results:
        lines += [
            f"Track {result.number:02d}: {result.title}",
            f"  {result.outcome}",
            f"  AccurateRip: {result.verification}",
        ]
        lines.extend(
            f"  Suspicious position: {position}"
            for position in result.suspicious_positions
        )
        lines.append("")

    return "\n".join(lines)
