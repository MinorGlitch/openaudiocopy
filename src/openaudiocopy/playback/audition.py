"""Map actual read results to playable regions of published output files."""

from dataclasses import dataclass
from pathlib import Path

from openaudiocopy.core.jobs.model import (
    JobResult,
    PassComparison,
    PassResult,
    TrackResult,
)
from openaudiocopy.core.models.operation import ReadPass
from openaudiocopy.core.models.output import AudioFile
from openaudiocopy.core.models.units import SampleFramePosition, SampleRange
from openaudiocopy.core.models.verification import VerificationStatus
from openaudiocopy.core.planning.plan import ExtractionPlan
from openaudiocopy.core.planning.rendered import retained_file


@dataclass(frozen=True, slots=True)
class Audition:
    track: int
    path: Path
    whole: SampleRange
    suspicious: tuple[SampleRange, ...]
    reason: str = ""


def _reasons(track: TrackResult, copy: PassResult) -> tuple[str, ...]:
    reasons = []
    suspicious = copy.recovery.suspicious_ranges
    if suspicious:
        reasons.append("Suspicious positions")
    # Reread audio that kept suspicious frames was delivered, not recovered.
    if any(
        all(
            reread.end <= region.start or region.end <= reread.start
            for region in suspicious
        )
        for reread in copy.recovery.reread_ranges
    ):
        reasons.append("Recovered by rereading")
    if track.comparison == PassComparison.MISMATCH:
        reasons.append("Test and Copy CRCs differ; exact position unknown")
    if (
        copy.accuraterip.status == VerificationStatus.MISMATCH
        and not copy.accuraterip.pressing_verified
    ):
        reasons.append("Copy did not match AccurateRip; exact position unknown")
    return tuple(reasons)


def _regions(
    file: AudioFile,
    track: int,
    sources: tuple[SampleRange, ...],
    correction: int,
) -> tuple[SampleRange, ...]:
    regions = []
    for source in sources:
        for span in file.spans:
            if span.track_number != track:
                continue
            origin = span.source.start + correction
            start = max(source.start, origin)
            end = min(source.end, origin + span.source.frames)
            if start >= end:
                continue
            regions.append(
                SampleRange(
                    SampleFramePosition(
                        max(0, span.file_start + start - origin - 88200)
                    ),
                    SampleFramePosition(
                        min(file.frames, span.file_start + end - origin + 88200)
                    ),
                )
            )

    merged: list[SampleRange] = []
    for region in sorted(regions, key=lambda item: item.start):
        if merged and region.start <= merged[-1].end:
            previous = merged.pop()
            region = SampleRange(previous.start, max(previous.end, region.end))
        merged.append(region)
    return tuple(merged)


def saved_auditions(result: JobResult, plan: ExtractionPlan) -> tuple[Audition, ...]:
    auditions = []
    for track in result.tracks:
        copy = track.pass_result(ReadPass.COPY)
        if copy is None:
            continue
        reasons = _reasons(track, copy)
        if not reasons:
            continue
        for file in plan.output.files_for(track.number):
            output = next(
                (
                    o
                    for o in result.outputs
                    if o.checked
                    and o.path.is_file()
                    and (
                        o.source_filename == file.filename
                        or (
                            o.source_filename is None
                            and track.number in o.track_numbers
                            and o.path.stem == Path(file.filename).stem
                        )
                    )
                ),
                None,
            )
            if output is None:
                continue

            if output.processing is not None:
                mapped = retained_file(file, output.processing.trim)
                if mapped is None:
                    continue
                file = mapped
            spans = [s for s in file.spans if s.track_number == track.number]
            if not spans:
                continue
            regions = _regions(
                file,
                track.number,
                copy.recovery.suspicious_ranges + copy.recovery.reread_ranges,
                plan.settings.read_offset_frames,
            )
            mismatch = track.comparison == PassComparison.MISMATCH or (
                copy.accuraterip.status == VerificationStatus.MISMATCH
                and not copy.accuraterip.pressing_verified
            )
            if not regions and not mismatch:
                continue
            # An image shares a file, but a track row still selects only that track.
            # A checksum mismatch identifies no exact sample; expose the track only.
            auditions.append(
                Audition(
                    track=track.number,
                    path=output.path,
                    whole=SampleRange(
                        min(s.file_range.start for s in spans),
                        max(s.file_range.end for s in spans),
                    ),
                    suspicious=regions,
                    reason="; ".join(reasons),
                )
            )
    return tuple(auditions)
