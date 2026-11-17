"""One temporary addressed PCM file, owned independently of encoder input files."""

import hashlib
from collections.abc import Iterator
from pathlib import Path

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.extraction.samples import PcmBlock
from openaudiocopy.core.models.output import OutputMode
from openaudiocopy.core.models.units import SampleFramePosition, SampleRange
from openaudiocopy.core.planning.plan import ExtractionPlan
from openaudiocopy.core.repair.model import RepairAudio
from openaudiocopy.core.verification.ctdb.disc import disc_geometry


def _merge(ranges: list[SampleRange], interval: SampleRange) -> list[SampleRange]:
    merged: list[SampleRange] = []
    for item in sorted((*ranges, interval), key=lambda value: value.start):
        if merged and merged[-1].end >= item.start:
            merged[-1] = SampleRange(merged[-1].start, max(merged[-1].end, item.end))
        else:
            merged.append(item)
    return merged


class RepairCapture:
    def __init__(
        self, directory: Path, extent: SampleRange, *, folder: str = ".repair"
    ) -> None:
        self.path = directory / folder / "audio.pcm"
        self.extent = extent
        self.ranges: list[SampleRange] = []
        self.missing: list[SampleRange] = []
        self.conflicting = False
        self.path.parent.mkdir()
        self.stream = self.path.open("x+b")

    def write(self, block: PcmBlock) -> None:
        interval = SampleRange(
            block.start, SampleFramePosition(block.start + block.frames)
        )
        if interval.start < self.extent.start or interval.end > self.extent.end:
            raise ValueError("Repair capture extends outside the extraction plan")
        # Gap choices can cause overlap between track reads. Never silently
        # select one version when those reads contain different audio.
        for previous in self.ranges:
            overlap = block.within(previous)
            if overlap is None:
                continue
            self.stream.seek((overlap.start - self.extent.start) * 4)
            if self.stream.read(len(overlap.pcm)) != overlap.pcm:
                self.conflicting = True

        self.stream.seek((block.start - self.extent.start) * 4)
        if self.stream.write(block.pcm) != len(block.pcm):
            raise OSError("Short temporary repair-audio write")
        self.ranges = _merge(self.ranges, interval)
        if not block.observed:
            self.missing = _merge(self.missing, interval)

    def finish(self, cancel: CancellationToken) -> RepairAudio | None:
        self.stream.close()
        if self.conflicting or self.ranges != [self.extent]:
            self.discard()
            return None
        digest = hashlib.sha256()
        with self.path.open("rb") as stream:
            while block := stream.read(262144):
                cancel.check()
                digest.update(block)
        return RepairAudio(
            self.path, self.extent, digest.hexdigest(), tuple(self.missing)
        )

    def discard(self) -> None:
        self.stream.close()
        self.path.unlink(missing_ok=True)
        if self.path.parent.exists():
            self.path.parent.rmdir()


def begin_capture(plan: ExtractionPlan, directory: Path) -> RepairCapture | None:
    if not (
        plan.settings.allow_ctdb_repair
        and plan.settings.use_ctdb
        and plan.operation.writes_audio
    ):
        return None
    try:
        disc_geometry(plan.layout)
    except ValueError:
        return None
    if not plan.complete_program:
        return None
    intervals = tuple(plan.read_range(track) for track in plan.tracks)
    extent = SampleRange(
        start=min(interval.start for interval in intervals),
        end=max(interval.end for interval in intervals),
    )
    return RepairCapture(
        directory,
        extent,
        folder=f".repair-{plan.job_id}"
        if plan.output_mode == OutputMode.RANGE
        else ".repair",
    )


def discard_repair_audio(audio: RepairAudio) -> None:
    audio.path.unlink(missing_ok=True)
    if audio.path.parent.exists():
        audio.path.parent.rmdir()


def blocks(audio: RepairAudio, cancel: CancellationToken) -> Iterator[PcmBlock]:
    """Read bounded addressed blocks and preserve explicit missing coverage."""
    if audio.path.stat().st_size != audio.extent.frames * 4:
        raise ValueError("Temporary repair audio has changed length")
    boundaries = {audio.extent.start, audio.extent.end}
    for interval in audio.missing_ranges:
        boundaries.update((interval.start, interval.end))
    ordered = sorted(boundaries)
    digest = hashlib.sha256()
    with audio.path.open("rb") as stream:
        for first, last in zip(ordered, ordered[1:], strict=False):
            observed = not any(
                item.start <= first < item.end for item in audio.missing_ranges
            )
            for start in range(first, last, 65536):
                cancel.check()
                size = min(last - start, 65536) * 4
                data = stream.read(size)
                if len(data) != size:
                    raise OSError("Temporary repair audio is truncated")
                digest.update(data)
                yield PcmBlock(SampleFramePosition(start), data, observed)
    if digest.hexdigest() != audio.sha256:
        raise ValueError("Temporary repair audio differs from the completed extraction")
