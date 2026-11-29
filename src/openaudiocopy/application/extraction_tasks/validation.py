"""Check retained audio and the inserted disc before combining separate runs."""

import logging
import os
import stat
from dataclasses import dataclass, replace

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import AudioDrive, SpeedSession
from openaudiocopy.core.extraction.drive_control import DriveControl
from openaudiocopy.core.extraction.saved_audio import (
    SavedAudio,
    SavedReadBlock,
    SavedReadStatus,
)
from openaudiocopy.core.extraction.secure.reader import SecureReader, SecureReadError
from openaudiocopy.core.models.drive_speed import SpeedReason
from openaudiocopy.core.models.operation import ReadPass
from openaudiocopy.core.models.units import (
    FRAMES_PER_SECTOR,
    SECTOR_BYTES,
    SampleFramePosition,
    SampleRange,
    SectorAddress,
    SectorCount,
)
from openaudiocopy.outputs.replacement import file_sha256
from openaudiocopy.outputs.saved_audio import (
    SavedAudioStore,
    plan_key,
    validate_saved_audio,
)

from .model import ExtractionTask


@dataclass(frozen=True, slots=True)
class _SavedSampleRegion:
    kind: ReadPass
    track: int
    source: SampleRange
    status: SavedReadStatus


def _accepted_regions(blocks: list[SavedReadBlock]) -> list[_SavedSampleRegion]:
    """Find complete sector coverage across adjacent accepted frame records."""
    regions: list[_SavedSampleRegion] = []
    for saved in sorted(blocks, key=lambda b: (b.kind, b.track, b.source.start)):
        block = _SavedSampleRegion(saved.kind, saved.track, saved.source, saved.status)
        if (
            regions
            and block.status == regions[-1].status == SavedReadStatus.ACCEPTED
            and (block.kind, block.track) == (regions[-1].kind, regions[-1].track)
            and block.source.start <= regions[-1].source.end
        ):
            previous = regions.pop()
            regions.append(
                replace(
                    previous,
                    source=SampleRange(
                        previous.source.start,
                        max(previous.source.end, block.source.end),
                    ),
                )
            )
        else:
            regions.append(block)
    return sorted(
        (
            block
            for block in regions
            if (block.source.start + 587) // 588 < block.source.end // 588
        ),
        key=lambda block: block.source.start,
    )


def _identity_sample(
    store: SavedAudioStore,
    region: _SavedSampleRegion,
    cancel: CancellationToken,
) -> tuple[SectorAddress, SectorCount, bytes] | None:
    first = (region.source.start + FRAMES_PER_SECTOR - 1) // FRAMES_PER_SECTOR
    end = region.source.end // FRAMES_PER_SECTOR
    count = SectorCount(min(4, end - first))
    reading = store.reading(region.kind, region.track)
    observed_pcm = None
    if region.status == SavedReadStatus.OBSERVED:
        observed = reading.observation(
            SectorAddress(first),
            SectorCount(region.source.frames // FRAMES_PER_SECTOR),
            cancel,
        )
        assert observed is not None
        observed_pcm = observed[0]

    # A coalesced accepted region can begin with silence despite retaining
    # minutes of identifiable music. Choose from saved audio before touching
    # the drive, so a different disc cannot influence the sample selection.
    starts = dict.fromkeys((first, (first + end - count) // 2, end - count))
    sample = None
    for position in starts:
        cancel.check()
        start = SectorAddress(position)
        if observed_pcm is None:
            pcm = reading.accepted(start, count, cancel)
            if pcm is None:
                # Later observations can leave previously accepted audio due
                # for reassessment. It cannot identify the disc until checked.
                continue
        else:
            offset = (start - first) * SECTOR_BYTES
            pcm = observed_pcm[offset : offset + count * SECTOR_BYTES]
        sample = start, count, pcm
        if pcm != pcm[:4] * (len(pcm) // 4):
            return sample

    return sample


def validate_resume(
    task: ExtractionTask, drive: AudioDrive, cancel: CancellationToken
) -> tuple[ExtractionTask, AudioDrive]:
    check_directory(task)
    check_outputs(task, cancel)
    task = replace(task, saved=recover_append(task, cancel), append_limit=None)
    check_disc(task, drive, cancel)

    layout = replace(task.plan.layout, media_id=drive.layout.media_id)
    if layout != drive.layout:
        enrich = getattr(drive, "with_layout", None)
        if enrich is None:
            raise ValueError("Reload the saved disc layout before resuming")
        drive = enrich(layout)
    plan = replace(task.plan, layout=layout)
    saved = replace(task.saved, plan_key=plan_key(plan)) if task.saved else None
    return replace(task, plan=plan, saved=saved), drive


def check_directory(task: ExtractionTask) -> None:
    info = task.working.lstat()
    if not stat.S_ISDIR(info.st_mode) or (info.st_dev, info.st_ino) != (
        task.device,
        task.inode,
    ):
        raise ValueError("The extraction working folder was replaced")


def check_outputs(task: ExtractionTask, cancel: CancellationToken) -> None:
    for path, digest in task.published:
        cancel.check()
        if path.is_symlink() or file_sha256(path, cancel) != digest:
            raise ValueError(f"Completed output changed or is missing: {path.name}")


def recover_append(
    task: ExtractionTask, cancel: CancellationToken
) -> SavedAudio | None:
    audio = task.saved
    if audio is None:
        return None
    if task.append_limit is not None:
        info = audio.path.lstat()
        if not stat.S_ISREG(info.st_mode) or (info.st_dev, info.st_ino) != (
            audio.device,
            audio.inode,
        ):
            raise ValueError("Saved recovery audio was replaced")
        if not audio.size <= info.st_size <= task.append_limit:
            raise ValueError("Saved recovery audio changed length")
        validate_saved_audio(replace(audio, size=info.st_size), cancel)
        with audio.path.open("r+b") as stream:
            opened = os.fstat(stream.fileno())
            if (opened.st_dev, opened.st_ino) != (audio.device, audio.inode):
                raise ValueError("Saved audio changed while opening")
            stream.truncate(audio.size)
            stream.flush()
            os.fsync(stream.fileno())
    validate_saved_audio(audio, cancel)
    return audio


def check_disc(
    task: ExtractionTask, drive: AudioDrive, cancel: CancellationToken
) -> None:
    """TOC and drive settings alone never authorize reusing previous disc audio."""
    if drive.info != task.plan.drive:
        raise ValueError("Resume requires the original drive and reading configuration")
    old, current = task.plan.layout, drive.layout
    if old.toc_hash != current.toc_hash or tuple(
        (t.number, t.start, t.end, t.kind) for t in old.tracks
    ) != tuple((t.number, t.start, t.end, t.kind) for t in current.tracks):
        raise ValueError("Insert the disc used for this extraction")
    audio = task.saved
    if audio is None or not (audio.blocks or audio.attempts):
        return  # No previous audio will be combined with this insertion.
    accepted = sorted(
        (
            b
            for b in audio.blocks
            if b.status in (SavedReadStatus.ACCEPTED, SavedReadStatus.OBSERVED)
        ),
        key=lambda b: b.source.start,
    )
    store = SavedAudioStore(audio)
    samples = []
    if accepted:
        regions = _accepted_regions(accepted)
        chosen = ()
        if regions:
            chosen = tuple(
                dict.fromkeys(
                    regions[i] for i in (0, len(regions) // 2, len(regions) - 1)
                )
            )
        for block in chosen:
            sample = _identity_sample(store, block, cancel)
            if sample is not None:
                samples.append(sample)
    accepted_samples = bool(samples)
    if not samples:
        for attempt in audio.attempts:
            previous = store.reading(attempt.kind, attempt.track).previous(
                attempt.source, old.media_id, cancel
            )
            if previous is not None:
                for observation in previous.observations[:3]:
                    count = SectorCount(min(4, len(observation.pcm) // 2352))
                    if count:
                        samples.append(
                            (observation.start, count, observation.pcm[: count * 2352])
                        )
    if not samples:
        if not audio.blocks and not any(a.observations for a in audio.attempts):
            return  # Interrupted before any previous audio was retained.
        raise ValueError(
            "Saved audio cannot identify this disc; start a new extraction"
        )
    informative = False
    with drive.open(current.media_id, cancel=cancel) as session:
        if session.layout.toc_hash != old.toc_hash:
            raise ValueError("The inserted disc changed during resume")
        # Identity reads own a separate session. A numeric cache-tested rate
        # must be selected on this session before it can confirm a fresh read.
        speed = task.plan.settings.speed
        tested = (
            session.allowed_read_speeds if isinstance(session, SpeedSession) else None
        )
        if speed.requested_kbps is not None and tested and None not in tested:
            control = DriveControl(session, speed, logging.getLogger(__name__).warning)
            control.set_speed(speed.requested_kbps, SpeedReason.SELECTED, cancel)
        for start, count, expected in samples:
            if expected == expected[:4] * (len(expected) // 4):
                continue
            available = next(
                (
                    SampleRange(
                        SampleFramePosition(a * 588), SampleFramePosition(b * 588)
                    )
                    for a, b in task.plan.layout.audio_regions()
                    if a <= start and start + count <= b
                ),
                None,
            )
            if available is None:
                continue
            reader = (
                SecureReader(
                    session,
                    drive.info,
                    available,
                    task.plan.settings.secure,
                )
                if drive.info.supports_fresh_reads
                else session
            )
            try:
                actual = reader.read(start, count, cancel)
            except SecureReadError:
                # Damage in one retained region does not identify a different
                # disc. Other preselected regions must still establish a match;
                # a successfully read mismatch below remains a hard rejection.
                continue
            if (
                actual.start != start
                or actual.media_id != current.media_id
                or actual.pcm != expected
            ):
                if not accepted_samples:
                    continue
                raise ValueError(
                    "The inserted disc's audio differs from the saved extraction"
                )
            informative = True
    if not informative:
        raise ValueError(
            "Saved audio cannot identify this disc; start a new extraction"
        )
