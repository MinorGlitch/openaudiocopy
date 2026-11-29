"""One owned PCM working file for accepted blocks and unconfirmed candidates."""

import hashlib
import json
import os
import stat
from collections.abc import Callable
from dataclasses import asdict, replace
from pathlib import Path

from openaudiocopy.core.c2 import valid_masks
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import ReadBlock
from openaudiocopy.core.extraction.samples import PcmBlock
from openaudiocopy.core.extraction.saved_audio import (
    PreviousRead,
    ReadWork,
    SavedAudio,
    SavedObservation,
    SavedPreviousRead,
    SavedReadAttempt,
    SavedReadBlock,
    SavedReadStatus,
    SavedReadWork,
    UnresolvedRead,
    subdivision_boundaries,
)
from openaudiocopy.core.models.operation import ReadPass
from openaudiocopy.core.models.units import (
    FRAMES_PER_SECTOR,
    SECTOR_BYTES,
    SampleFramePosition,
    SampleRange,
    SectorAddress,
    SectorCount,
    sector_position,
)
from openaudiocopy.core.planning.plan import ExtractionPlan

from .replacement import file_sha256


def plan_key(plan: ExtractionPlan) -> str:
    """Only the retry budget and temporary output location may change."""
    data = asdict(plan)
    data.pop("destination")
    data["settings"]["secure"].pop("quality")
    encoded = json.dumps(data, sort_keys=True, default=str).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _check_file(audio: SavedAudio) -> None:
    info = audio.path.lstat()
    if (
        not stat.S_ISREG(info.st_mode)
        or (info.st_dev, info.st_ino) != (audio.device, audio.inode)
        or info.st_size != audio.size
    ):
        raise ValueError("Saved recovery audio has been replaced or changed length")


def _read(audio: SavedAudio, block: SavedReadBlock) -> bytes:
    return _read_bytes(audio, block.offset, block.source.frames * 4, block.sha256)


def _read_bytes(audio: SavedAudio, offset: int, size: int, sha256: str) -> bytes:
    _check_file(audio)
    if offset < 0 or size <= 0 or offset + size > audio.size:
        raise ValueError("Saved audio block lies outside the working file")
    with audio.path.open("rb") as stream:
        opened = os.fstat(stream.fileno())
        if (opened.st_dev, opened.st_ino) != (audio.device, audio.inode):
            raise ValueError("Saved recovery audio changed while opening")
        stream.seek(offset)
        pcm = stream.read(size)
    if len(pcm) != size or hashlib.sha256(pcm).hexdigest() != sha256:
        raise ValueError("Saved recovery audio has changed")
    return pcm


def _read_masks(audio: SavedAudio, observation: SavedObservation) -> bytes | None:
    if observation.c2_masks_sha256 is None:
        return None
    masks = _read_bytes(
        audio,
        observation.offset + observation.frames * 4,
        observation.frames,
        observation.c2_masks_sha256,
    )
    if not valid_masks(masks, observation.frames):
        raise ValueError("Invalid saved C2 byte masks")
    return masks


def validate_saved_audio(audio: SavedAudio, cancel: CancellationToken) -> None:
    _check_file(audio)
    for block in audio.blocks:
        cancel.check()
        _read(audio, block)
    histories: list[SavedReadAttempt | SavedPreviousRead] = list(audio.attempts)
    if audio.previous_read is not None:
        previous = audio.previous_read
        _read_bytes(
            audio, previous.pcm_offset, previous.source.frames * 4, previous.pcm_sha256
        )
        histories.append(previous)
    for attempt in histories:
        for observation in attempt.observations:
            cancel.check()
            _read_bytes(
                audio, observation.offset, observation.frames * 4, observation.sha256
            )
            _read_masks(audio, observation)


def discard_saved_audio(audio: SavedAudio, cancel: CancellationToken) -> None:
    # Check everything before removing anything, including replaced empty files.
    if set(audio.path.parent.iterdir()) != {audio.path}:
        raise ValueError("Recovery folder contains files this extraction does not own")
    validate_saved_audio(audio, cancel)
    audio.path.unlink()
    audio.path.parent.rmdir()


def _combine_portions(
    portions: tuple[PcmBlock, ...], cancel: CancellationToken
) -> tuple[PcmBlock, ...]:
    """Coalesce consistent coverage without retaining placeholders for gaps."""
    combined = []
    start = SampleFramePosition(0)
    pcm = bytearray()
    for part in sorted(portions, key=lambda part: part.start):
        cancel.check()
        if (
            type(part.start) is not int
            or not isinstance(part.pcm, bytes)
            or not part.pcm
            or len(part.pcm) % 4
            or part.observed is not True
        ):
            raise ValueError("Confirmed audio requires complete observed frames")

        end = start + len(pcm) // 4
        if pcm and part.start > end:
            combined.append(PcmBlock(start, bytes(pcm), observed=True))
            pcm.clear()
        if not pcm:
            start = part.start
            pcm.extend(part.pcm)
            continue

        overlap = min(end - part.start, part.frames)
        offset = (part.start - start) * 4
        if pcm[offset : offset + overlap * 4] != part.pcm[: overlap * 4]:
            raise ValueError("Confirmed audio portions disagree")
        pcm.extend(part.pcm[overlap * 4 :])

    if pcm:
        combined.append(PcmBlock(start, bytes(pcm), observed=True))
    return tuple(combined)


def _uncovered_portions(
    portions: tuple[PcmBlock, ...],
    accepted: tuple[PcmBlock, ...],
    cancel: CancellationToken,
) -> tuple[PcmBlock, ...]:
    """Check every existing overlap before any new part can be saved."""
    additions = []
    index = 0
    for part in portions:
        cancel.check()
        first = part.start
        end = part.start + part.frames
        while index < len(accepted) and (
            accepted[index].start + accepted[index].frames <= first
        ):
            index += 1
        for old_index in range(index, len(accepted)):
            old = accepted[old_index]
            if old.start >= end:
                break
            left = max(first, old.start)
            right = min(end, old.start + old.frames)
            observed = part.pcm[(left - part.start) * 4 : (right - part.start) * 4]
            previous = old.pcm[(left - old.start) * 4 : (right - old.start) * 4]
            if observed != previous:
                raise ValueError("Cannot replace accepted audio with another read")
            if first < left:
                additions.append(
                    PcmBlock(
                        first,
                        part.pcm[(first - part.start) * 4 : (left - part.start) * 4],
                        observed=True,
                    )
                )
            first = SampleFramePosition(right)
        if first < end:
            additions.append(
                PcmBlock(first, part.pcm[(first - part.start) * 4 :], observed=True)
            )
    return tuple(additions)


def _covered(source: SampleRange, accepted: list[SampleRange]) -> bool:
    position = source.start
    for span in accepted:
        if span.end <= position:
            continue
        if span.start > position:
            return False
        position = max(position, span.end)
        if position >= source.end:
            return True
    return False


class SavedAudioStore:
    def __init__(self, audio: SavedAudio) -> None:
        self.changed: Callable[[], None] | None = None
        self.appending: Callable[[SavedAudio, int], None] | None = None
        self._snapshot_blocks: tuple[SavedReadBlock, ...] | None = None
        self._snapshot_attempts: tuple[SavedReadAttempt, ...] | None = None
        self._snapshot_work: tuple[SavedReadWork, ...] | None = None
        self._audio = audio
        self._previous_read = audio.previous_read
        self._blocks = list(audio.blocks)
        self._by_track: dict[tuple[ReadPass, int], list[SavedReadBlock]] = {}
        self._exact: dict[tuple[ReadPass, int, SampleRange], SavedReadBlock] = {}
        self._attempts = {
            (attempt.kind, attempt.track, attempt.source): attempt
            for attempt in audio.attempts
        }
        self._work = {
            (record.kind, record.track, record.work.source): record
            for record in audio.work
        }
        if len(self._work) != len(audio.work):
            raise ValueError("Duplicate saved recovery work")
        owners: dict[tuple[ReadPass, int], list[SampleRange]] = {}
        for record in audio.work:
            spans = owners.setdefault((record.kind, record.track), [])
            if any(
                span.start < record.work.source.end
                and record.work.source.start < span.end
                for span in spans
            ):
                raise ValueError("Saved recovery work owners overlap")
            spans.append(record.work.source)
        histories: list[SavedReadAttempt | SavedPreviousRead] = list(audio.attempts)
        if audio.previous_read is not None:
            histories.append(audio.previous_read)
        for history in histories:
            if not any(
                span.start <= history.source.start and history.source.end <= span.end
                for span in owners.get((history.kind, history.track), ())
            ):
                raise ValueError("Saved recovery history has no work owner")
        for block in self._blocks:
            self._by_track.setdefault((block.kind, block.track), []).append(block)
            self._exact[block.kind, block.track, block.source] = block

    @classmethod
    def create(cls, plan: ExtractionPlan, directory: Path) -> SavedAudioStore:
        folder = directory / f".recovery-{plan.job_id}"
        folder.mkdir()
        path = folder / "audio.pcm"
        try:
            with path.open("xb") as stream:
                info = os.fstat(stream.fileno())
        except BaseException:
            folder.rmdir()
            raise
        return cls(
            SavedAudio(
                path=path,
                device=info.st_dev,
                inode=info.st_ino,
                size=0,
                plan_key=plan_key(plan),
                blocks=(),
                work=(),
            )
        )

    @classmethod
    def reopen(
        cls, audio: SavedAudio, plan: ExtractionPlan, cancel: CancellationToken
    ) -> SavedAudioStore:
        if audio.plan_key != plan_key(plan):
            raise ValueError("Saved audio belongs to a different extraction plan")
        validate_saved_audio(audio, cancel)
        return cls(audio)

    def snapshot(self) -> SavedAudio:
        if self._snapshot_blocks is None:
            self._snapshot_blocks = tuple(self._blocks)
        if self._snapshot_attempts is None:
            self._snapshot_attempts = tuple(self._attempts.values())
        if self._snapshot_work is None:
            self._snapshot_work = tuple(self._work.values())
        return SavedAudio(
            path=self._audio.path,
            device=self._audio.device,
            inode=self._audio.inode,
            size=self._audio.size,
            plan_key=self._audio.plan_key,
            blocks=self._snapshot_blocks,
            work=self._snapshot_work,
            attempts=self._snapshot_attempts,
            output_hashes=self._audio.output_hashes,
            previous_read=self._previous_read,
        )

    def protect_outputs(
        self, paths: tuple[Path, ...], cancel: CancellationToken
    ) -> None:
        if self._audio.output_hashes:
            raise ValueError("The original output set is already recorded")
        self._audio = replace(
            self._audio,
            output_hashes=tuple((path, file_sha256(path, cancel)) for path in paths),
        )

    def reading(self, kind: ReadPass, track: int) -> SavedTrackAudio:
        return SavedTrackAudio(self, kind, track)

    def _publish_coverage(
        self,
        blocks: list[SavedReadBlock],
        attempts: dict[tuple[ReadPass, int, SampleRange], SavedReadAttempt],
        previous_read: SavedPreviousRead | None,
    ) -> None:
        """Publish prepared coverage and its retry state before notifying callers."""
        by_track: dict[tuple[ReadPass, int], list[SavedReadBlock]] = {}
        exact: dict[tuple[ReadPass, int, SampleRange], SavedReadBlock] = {}
        for block in blocks:
            by_track.setdefault((block.kind, block.track), []).append(block)
            exact[block.kind, block.track, block.source] = block

        # All validation, PCM appends and cancellation checks precede this step.
        # A failing callback must observe the entire new state, including cleared
        # comparison markers, rather than a mixture of old and new coverage.
        self._blocks = blocks
        self._by_track = by_track
        self._exact = exact
        self._attempts = attempts
        self._previous_read = previous_read
        self._snapshot_blocks = None
        self._snapshot_attempts = None
        if self.changed is not None:
            self.changed()

    def _save_unconfirmed(self, block: SavedReadBlock, pcm: bytes) -> None:
        _check_file(self._audio)
        key = block.kind, block.track, block.source
        previous = self._exact.get(key)
        if previous is not None:
            _read(self._audio, previous)
            if previous.status == SavedReadStatus.ACCEPTED:
                raise ValueError("Cannot replace accepted audio with another read")

        # Append before changing the index. An interrupted write must not destroy
        # a candidate or accepted block needed by another recovery attempt.
        offset = self._append(pcm)

        saved = SavedReadBlock(
            kind=block.kind,
            track=block.track,
            source=block.source,
            offset=offset,
            sha256=hashlib.sha256(pcm).hexdigest(),
            status=block.status,
            unresolved=block.unresolved,
            independent=block.independent,
        )
        if previous is not None:
            self._blocks.remove(previous)
            self._by_track[block.kind, block.track].remove(previous)
        self._blocks.append(saved)
        self._snapshot_blocks = None
        self._by_track.setdefault((block.kind, block.track), []).append(saved)
        self._exact[key] = saved
        self._audio = replace(
            self._audio,
            size=max(self._audio.size, offset + len(pcm)),
            blocks=(),
            attempts=(),
        )

        if self.changed is not None:
            self.changed()

    def _append(self, data: bytes) -> int:
        _check_file(self._audio)
        offset = self._audio.size
        if self.appending is not None:
            self.appending(self.snapshot(), offset + len(data))
        with self._audio.path.open("r+b") as stream:
            info = os.fstat(stream.fileno())
            if (info.st_dev, info.st_ino) != (self._audio.device, self._audio.inode):
                raise ValueError("Saved recovery audio changed while opening")
            stream.seek(offset)
            try:
                if stream.write(data) != len(data):
                    raise OSError("Short recovery-observation write")
                stream.flush()
                if self.changed is not None:
                    os.fsync(stream.fileno())
            except BaseException:
                stream.truncate(offset)
                raise
        self._audio = replace(self._audio, size=offset + len(data))
        return offset


class SavedTrackAudio:
    def __init__(self, store: SavedAudioStore, kind: ReadPass, track: int) -> None:
        self.store, self.kind, self.track = store, kind, track
        self._recent_observations: tuple[SavedObservation, ...] = ()

    def snapshot(self) -> SavedAudio:
        return self.store.snapshot()

    def read_work(self) -> tuple[ReadWork, ...]:
        return tuple(
            record.work
            for record in self.store._work.values()
            if (record.kind, record.track) == (self.kind, self.track)
        )

    def _require_work(self, source: SampleRange) -> None:
        if not any(
            work.source.start <= source.start and source.end <= work.source.end
            for work in self.read_work()
        ):
            raise ValueError("Saved recovery history has no work owner")

    def save_work(self, work: ReadWork, cancel: CancellationToken) -> None:
        cancel.check()
        key = self.kind, self.track, work.source
        previous = self.store._work.get(key)
        if previous is not None:
            if work.attempts < previous.work.attempts:
                raise ValueError("Recovery work cannot be refunded")
        elif any(
            old.source.start < work.source.end and work.source.start < old.source.end
            for old in self.read_work()
        ):
            raise ValueError("Recovery work owners overlap")

        self.store._work[key] = SavedReadWork(self.kind, self.track, work)
        self.store._snapshot_work = None
        self.flush()

    def flush(self) -> None:
        if self.store.changed is not None:
            self.store.changed()

    def previous_read(
        self, media_id: str, cancel: CancellationToken
    ) -> PreviousRead | None:
        previous = self.store._previous_read
        if previous is None or (previous.kind, previous.track) != (
            self.kind,
            self.track,
        ):
            return None
        observations = []
        for index, item in enumerate(previous.observations):
            cancel.check()
            pcm = _read_bytes(
                self.store._audio, item.offset, item.frames * 4, item.sha256
            )
            flags = _read_masks(self.store._audio, item)
            observations.append(
                ReadBlock(media_id, item.start, pcm, index + 1, True, flags)
            )
        return PreviousRead(
            source=previous.source,
            pcm=_read_bytes(
                self.store._audio,
                previous.pcm_offset,
                previous.source.frames * 4,
                previous.pcm_sha256,
            ),
            attempts=previous.attempts,
            observations=tuple(observations),
            completed_read_count=previous.completed_read_count,
            subdivision_reads=previous.subdivision_reads,
        )

    def _observation_records(
        self,
        blocks: tuple[ReadBlock, ...],
        previous: tuple[SavedObservation, ...],
        cancel: CancellationToken,
    ) -> tuple[SavedObservation, ...]:
        # Sharing immutable stored bytes does not merge acquisitions: every
        # original keeps its own entry and restored identity in the result.
        existing = {
            (item.start, item.sha256, item.c2_masks_sha256): item
            for history in (self._recent_observations, previous)
            for item in history
        }
        records = []
        for block in blocks:
            cancel.check()
            if block.c2_masks is not None and not valid_masks(
                block.c2_masks, len(block.pcm) // 4
            ):
                raise ValueError("Invalid original C2 byte masks")
            digest = hashlib.sha256(block.pcm).hexdigest()
            flags = (
                hashlib.sha256(block.c2_masks).hexdigest()
                if block.c2_masks is not None
                else None
            )
            old = existing.get((block.start, digest, flags))
            if old is not None:
                records.append(old)
                continue
            offset = self.store._append(block.pcm + (block.c2_masks or b""))
            records.append(
                SavedObservation(
                    block.start, offset, len(block.pcm) // 4, digest, flags
                )
            )
        self._recent_observations = tuple(records)
        return self._recent_observations

    def save_previous_read(
        self, previous: PreviousRead, cancel: CancellationToken
    ) -> None:
        self._require_work(previous.source)
        old = self.store._previous_read
        same = old is not None and (old.kind, old.track, old.source) == (
            self.kind,
            self.track,
            previous.source,
        )
        records = self._observation_records(
            previous.observations,
            old.observations if same and old is not None else (),
            cancel,
        )
        digest = hashlib.sha256(previous.pcm).hexdigest()
        if same and old is not None and old.pcm_sha256 == digest:
            offset = old.pcm_offset
        else:
            offset = self.store._append(previous.pcm)
        self.store._previous_read = SavedPreviousRead(
            kind=self.kind,
            track=self.track,
            source=previous.source,
            attempts=previous.attempts,
            observations=records,
            pcm_offset=offset,
            pcm_sha256=digest,
            completed_read_count=previous.completed_read_count,
            subdivision_reads=previous.subdivision_reads,
        )
        if self.store.changed is not None:
            self.store.changed()

    def reject_previous_read(
        self,
        previous: PreviousRead,
        cancel: CancellationToken,
        *,
        position_disputed: bool = False,
    ) -> None:
        # First retain the exact contradicting history. An interrupted removal
        # still leaves a context that must be audited before accepted PCM is reused.
        self.save_previous_read(previous, cancel)
        record = self.store._previous_read
        assert record is not None
        replacements, _ = self._outside_accepted(previous.source, cancel)
        pending = SavedReadAttempt(
            kind=self.kind,
            track=self.track,
            source=previous.source,
            attempts=previous.attempts,
            observations=record.observations,
            unresolved=(previous.source,),
            inherited_reads=len(record.observations),
            subdivision_reads=record.subdivision_reads,
            position_disputed=position_disputed,
            recovering=True,
            check_after_reads=len(record.observations),
        )
        cancel.check()
        attempts = dict(self.store._attempts)
        attempts[self.kind, self.track, previous.source] = pending
        self.store._publish_coverage(replacements, attempts, previous_read=None)

    def observation(
        self, start: SectorAddress, count: SectorCount, cancel: CancellationToken
    ) -> tuple[bytes, bool] | None:
        span = SampleRange(
            sector_position(start), sector_position(SectorAddress(start + count))
        )
        block = self.store._exact.get((self.kind, self.track, span))
        if block is None or block.status != SavedReadStatus.OBSERVED:
            return None
        cancel.check()
        return _read(self.store._audio, block), block.independent

    def save_observation(self, block: ReadBlock, cancel: CancellationToken) -> None:
        cancel.check()
        if not block.pcm or len(block.pcm) % SECTOR_BYTES:
            raise ValueError("Saved sequential audio requires complete sectors")
        self.store._save_unconfirmed(
            SavedReadBlock(
                kind=self.kind,
                track=self.track,
                source=SampleRange(
                    sector_position(block.start),
                    SampleFramePosition(
                        block.start * FRAMES_PER_SECTOR + len(block.pcm) // 4
                    ),
                ),
                offset=0,
                sha256="",
                status=SavedReadStatus.OBSERVED,
                independent=block.fresh,
            ),
            block.pcm,
        )

    def accepted(
        self, start: SectorAddress, count: SectorCount, cancel: CancellationToken
    ) -> bytes | None:
        return self.read(start, count, cancel, candidates=False)

    def accepted_portions(
        self, source: SampleRange, cancel: CancellationToken
    ) -> tuple[PcmBlock, ...]:
        cancel.check()
        portions = []
        for block in self.store._by_track.get((self.kind, self.track), ()):
            if (
                block.status != SavedReadStatus.ACCEPTED
                or block.source.end <= source.start
                or block.source.start >= source.end
            ):
                continue
            cancel.check()
            part = PcmBlock(
                block.source.start, _read(self.store._audio, block), observed=True
            ).within(source)
            if part is not None:
                portions.append(part)
        return _combine_portions(tuple(portions), cancel)

    def accepted_ranges(
        self, source: SampleRange, cancel: CancellationToken
    ) -> tuple[SampleRange, ...]:
        """Return current confirmed coverage without materializing PCM."""
        cancel.check()
        spans = []
        for block in self.store._by_track.get((self.kind, self.track), ()):
            cancel.check()
            if block.status != SavedReadStatus.ACCEPTED:
                continue
            first = max(source.start, block.source.start)
            last = min(source.end, block.source.end)
            if first < last:
                spans.append(SampleRange(first, last))
        merged: list[SampleRange] = []
        for span in sorted(spans, key=lambda span: span.start):
            if merged and span.start <= merged[-1].end:
                merged[-1] = SampleRange(
                    merged[-1].start, max(merged[-1].end, span.end)
                )
            else:
                merged.append(span)
        return tuple(merged)

    def save_confirmed(
        self, portions: tuple[PcmBlock, ...], cancel: CancellationToken
    ) -> None:
        cancel.check()
        portions = _combine_portions(portions, cancel)
        if not portions:
            return

        existing = self._accepted_intersections(portions, cancel)
        additions = _uncovered_portions(portions, existing, cancel)
        cancel.check()

        # Append every validated portion before publishing coverage. An
        # interrupted batch must not clear a due comparison halfway through.
        replacements = self._append_confirmed(self.store._blocks, additions, cancel)
        replacements, attempts = self._settled_coverage(
            replacements, dict(self.store._attempts), portions
        )
        cancel.check()
        if replacements != self.store._blocks or attempts != self.store._attempts:
            self.store._publish_coverage(
                replacements, attempts, self.store._previous_read
            )

    def replace_confirmed(
        self,
        source: SampleRange,
        portions: tuple[PcmBlock, ...],
        cancel: CancellationToken,
        *,
        settle: bool = True,
    ) -> None:
        """Publish the current partial check without retaining withdrawn coverage."""
        cancel.check()
        key = self.kind, self.track, source
        pending = self.store._attempts.get(key)
        if pending is None:
            raise ValueError("Partial replacement requires a pending range")
        portions = _combine_portions(portions, cancel)
        if any(
            not part.observed
            or part.start < source.start
            or part.start + part.frames > source.end
            for part in portions
        ):
            raise ValueError("Confirmed audio exceeds its requested range")

        replacements, _ = self._outside_accepted(source, cancel)
        replacements = self._append_confirmed(replacements, portions, cancel)
        cancel.check()
        # Appending may be interrupted. Keep old coverage and the due-check
        # marker until every new portion is ready, then publish them together.
        attempts = dict(self.store._attempts)
        attempts[key] = replace(
            pending, check_after_reads=None, needs_following_context=False
        )
        if settle:
            replacements, attempts = self._settled_coverage(
                replacements, attempts, portions
            )
        self.store._publish_coverage(replacements, attempts, self.store._previous_read)

    def invalidate_accepted(
        self, source: SampleRange, cancel: CancellationToken
    ) -> None:
        cancel.check()
        if not source.frames:
            return

        replacements, changed = self._outside_accepted(source, cancel)
        if not changed:
            return

        key = self.kind, self.track, source
        pending = self.store._attempts.get(key)
        completed = (
            replace(
                pending,
                check_after_reads=None,
                needs_following_context=False,
                rejected_originals=len(pending.observations),
            )
            if pending is not None
            else None
        )
        cancel.check()

        # Publish every clipped record together. Original packets, retry counts
        # and candidate bytes stay intact, and accepted slices use their old PCM.
        # The conflicting round has finished: its marker must disappear in the
        # same publication so Resume cannot accept that rejected result afresh.
        attempts = dict(self.store._attempts)
        if completed is not None:
            attempts[key] = completed
        self.store._publish_coverage(replacements, attempts, self.store._previous_read)

    def _append_confirmed(
        self,
        blocks: list[SavedReadBlock],
        portions: tuple[PcmBlock, ...],
        cancel: CancellationToken,
    ) -> list[SavedReadBlock]:
        """Prepare accepted records without publishing any of their coverage."""
        added = []
        for part in portions:
            cancel.check()
            offset = self.store._append(part.pcm)
            added.append(
                SavedReadBlock(
                    kind=self.kind,
                    track=self.track,
                    source=SampleRange(
                        part.start, SampleFramePosition(part.start + part.frames)
                    ),
                    offset=offset,
                    sha256=hashlib.sha256(part.pcm).hexdigest(),
                    status=SavedReadStatus.ACCEPTED,
                )
            )
        replaced = {(block.kind, block.track, block.source) for block in added}
        return [
            block
            for block in blocks
            if (block.kind, block.track, block.source) not in replaced
        ] + added

    def _outside_accepted(
        self, source: SampleRange, cancel: CancellationToken
    ) -> tuple[list[SavedReadBlock], bool]:
        replacements = []
        changed = False
        for block in self.store._blocks:
            cancel.check()
            if (
                block.kind != self.kind
                or block.track != self.track
                or block.status != SavedReadStatus.ACCEPTED
                or block.source.end <= source.start
                or block.source.start >= source.end
            ):
                replacements.append(block)
                continue

            pcm = _read(self.store._audio, block)
            for first, end in (
                (block.source.start, min(block.source.end, source.start)),
                (max(block.source.start, source.end), block.source.end),
            ):
                if first >= end:
                    continue
                offset = (first - block.source.start) * 4
                retained = pcm[offset : (end - block.source.start) * 4]
                replacements.append(
                    replace(
                        block,
                        source=SampleRange(first, end),
                        offset=block.offset + offset,
                        sha256=hashlib.sha256(retained).hexdigest(),
                    )
                )
            changed = True
        return replacements, changed

    def replace_complete(
        self, source: SampleRange, pcm: bytes, cancel: CancellationToken
    ) -> None:
        """Publish a complete current check over an unfinished partial result."""
        cancel.check()
        key = self.kind, self.track, source
        if (
            not source.frames
            or source.start % FRAMES_PER_SECTOR
            or source.end % FRAMES_PER_SECTOR
            or len(pcm) != source.frames * 4
            or key not in self.store._attempts
        ):
            raise ValueError("Complete replacement requires a pending whole range")

        replacements, _ = self._outside_accepted(source, cancel)
        replacements = [
            block
            for block in replacements
            if not (
                block.kind == self.kind
                and block.track == self.track
                and source.start <= block.source.start
                and block.source.end <= source.end
            )
        ]
        replacements = self._append_confirmed(
            replacements, (PcmBlock(source.start, pcm, observed=True),), cancel
        )

        # Old partial PCM and the due-check marker remain visible until the
        # complete replacement has been appended. Publish the new coverage and
        # settled range together, including when a callback interrupts afterward.
        attempts = dict(self.store._attempts)
        attempts.pop(key)
        self.store._publish_coverage(replacements, attempts, self.store._previous_read)

    def _accepted_intersections(
        self, portions: tuple[PcmBlock, ...], cancel: CancellationToken
    ) -> tuple[PcmBlock, ...]:
        """Read only saved coverage that intersects the proposed portions."""
        blocks = sorted(
            (
                block
                for block in self.store._by_track.get((self.kind, self.track), ())
                if block.status == SavedReadStatus.ACCEPTED
            ),
            key=lambda block: block.source.start,
        )
        existing = []
        index = 0
        for block in blocks:
            cancel.check()
            while index < len(portions) and (
                portions[index].start + portions[index].frames <= block.source.start
            ):
                index += 1
            if index == len(portions):
                break
            if portions[index].start >= block.source.end:
                continue

            saved = PcmBlock(
                block.source.start, _read(self.store._audio, block), observed=True
            )
            for part_index in range(index, len(portions)):
                part = portions[part_index]
                if part.start >= block.source.end:
                    break
                clipped = saved.within(
                    SampleRange(
                        part.start, SampleFramePosition(part.start + part.frames)
                    )
                )
                if clipped is not None:
                    existing.append(clipped)
        return _combine_portions(tuple(existing), cancel)

    def _settled_coverage(
        self,
        blocks: list[SavedReadBlock],
        attempts: dict[tuple[ReadPass, int, SampleRange], SavedReadAttempt],
        portions: tuple[PcmBlock, ...],
    ) -> tuple[
        list[SavedReadBlock],
        dict[tuple[ReadPass, int, SampleRange], SavedReadAttempt],
    ]:
        """Remove covered retry state from a prepared, unpublished update."""
        accepted = sorted(
            (
                block.source
                for block in blocks
                if block.kind == self.kind
                and block.track == self.track
                and block.status == SavedReadStatus.ACCEPTED
            ),
            key=lambda source: source.start,
        )
        for key in tuple(attempts):
            kind, track, source = key
            if kind != self.kind or track != self.track:
                continue
            if not any(
                part.start < source.end and part.start + part.frames > source.start
                for part in portions
            ):
                continue
            if _covered(source, accepted):
                del attempts[key]
        retained = [
            block
            for block in blocks
            if not (
                block.kind == self.kind
                and block.track == self.track
                and block.status == SavedReadStatus.CANDIDATE
                and _covered(block.source, accepted)
            )
        ]
        return retained, attempts

    def previous(
        self, source: SampleRange, media_id: str, cancel: CancellationToken
    ) -> UnresolvedRead | None:
        attempt = self.store._attempts.get((self.kind, self.track, source))
        if attempt is None:
            return None
        observations = []
        for number, item in enumerate(attempt.observations, 1):
            cancel.check()
            pcm = _read_bytes(
                self.store._audio, item.offset, item.frames * 4, item.sha256
            )
            c2 = _read_masks(self.store._audio, item)
            observations.append(ReadBlock(media_id, item.start, pcm, number, True, c2))
        return UnresolvedRead(
            source=source,
            attempts=attempt.attempts,
            observations=tuple(observations),
            unresolved=attempt.unresolved,
            assessed=attempt.assessed,
            check_after_reads=attempt.check_after_reads,
            rejected_rounds=attempt.rejected_rounds,
            inherited_reads=attempt.inherited_reads,
            subdivision_reads=attempt.subdivision_reads,
            cache_read_errors=attempt.cache_read_errors,
            rejected_originals=attempt.rejected_originals,
            split_pending=attempt.split_pending,
            position_disputed=attempt.position_disputed,
            recovering=attempt.recovering,
            needs_following_context=attempt.needs_following_context,
        )

    def pending_checks(self, source: SampleRange) -> tuple[SampleRange, ...]:
        return tuple(
            span
            for (kind, track, span), attempt in self.store._attempts.items()
            if kind == self.kind
            and track == self.track
            and span.start < source.end
            and source.start < span.end
            and (
                attempt.split_pending
                or (
                    attempt.check_after_reads is not None
                    and len(attempt.observations) >= attempt.check_after_reads
                )
            )
        )

    def prepare_range(self, source: SampleRange, cancel: CancellationToken) -> None:
        """Preserve a containing parent's quota when a retry requests less audio."""
        if (self.kind, self.track, source) in self.store._attempts:
            return
        for (kind, track, span), attempt in tuple(self.store._attempts.items()):
            if (
                kind != self.kind
                or track != self.track
                or span.start > source.start
                or span.end < source.end
            ):
                continue
            if self.pending_checks(span):
                raise ValueError("Finish the pending comparison before splitting it")
            boundaries = sorted({span.start, source.start, source.end, span.end})
            children = tuple(
                SampleRange(first, last)
                for first, last in zip(boundaries, boundaries[1:], strict=False)
            )
            self.subdivide(
                span,
                children,
                cancel,
                check_after_reads=len(attempt.observations),
            )
            return

    def pending_boundaries(
        self, source: SampleRange
    ) -> tuple[SampleFramePosition, ...]:
        return tuple(
            sorted(
                {
                    boundary
                    for (kind, track, span) in self.store._attempts
                    if kind == self.kind and track == self.track
                    for boundary in (span.start, span.end)
                    if source.start < boundary < source.end
                }
            )
        )

    def subdivide(
        self,
        source: SampleRange,
        children: tuple[SampleRange, ...],
        cancel: CancellationToken,
        *,
        check_after_reads: int | None = None,
    ) -> None:
        cancel.check()
        key = self.kind, self.track, source
        previous = self.store._attempts.get(key)
        if previous is None or previous.attempts < 1 or len(children) < 2:
            raise ValueError("Subdivision requires a saved pending read")

        position = source.start
        replacements = {}
        for child in children:
            if (
                child.start != position
                or not child.frames
                or child.start % FRAMES_PER_SECTOR
                or child.end % FRAMES_PER_SECTOR
                or child.end > source.end
            ):
                raise ValueError("Child reads must exactly partition the parent")
            child_key = self.kind, self.track, child
            if child_key in self.store._attempts:
                raise ValueError("Child read already has a retry history")
            replacements[child_key] = replace(
                previous,
                source=child,
                split_pending=False,
                unresolved=(child,) if previous.unresolved else (),
                assessed=False,
                check_after_reads=check_after_reads if previous.unresolved else None,
                needs_following_context=False,
                subdivision_reads=subdivision_boundaries(previous),
                inherited_reads=(
                    previous.inherited_reads
                    if child.start == source.start
                    else len(previous.observations)
                ),
            )
            position = child.end
        if position != source.end:
            raise ValueError("Child reads must exactly partition the parent")

        # Share stored original packets; splitting must not append copies of
        # their PCM or publish only part of the new range partition.
        del self.store._attempts[key]
        self.store._attempts.update(replacements)
        self.store._snapshot_attempts = None
        if self.store.changed is not None:
            self.store.changed()

    def failed(self, attempt: UnresolvedRead, cancel: CancellationToken) -> None:
        self._require_work(attempt.source)
        key = self.kind, self.track, attempt.source
        previous = self.store._attempts.get(key)
        records = self._observation_records(
            attempt.observations,
            previous.observations if previous is not None else (),
            cancel,
        )
        self.store._attempts[key] = SavedReadAttempt(
            kind=self.kind,
            track=self.track,
            source=attempt.source,
            attempts=attempt.attempts,
            observations=tuple(records),
            unresolved=attempt.unresolved,
            assessed=attempt.assessed,
            check_after_reads=attempt.check_after_reads,
            rejected_rounds=attempt.rejected_rounds,
            inherited_reads=attempt.inherited_reads,
            subdivision_reads=attempt.subdivision_reads,
            cache_read_errors=attempt.cache_read_errors,
            rejected_originals=attempt.rejected_originals,
            split_pending=attempt.split_pending,
            position_disputed=attempt.position_disputed,
            recovering=attempt.recovering,
            needs_following_context=attempt.needs_following_context,
        )
        self.store._snapshot_attempts = None
        if self.store.changed is not None:
            self.store.changed()

    def read(
        self,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
        *,
        candidates: bool,
    ) -> bytes | None:
        if count <= 0:
            raise ValueError("Saved audio requires a positive sector count")
        first = sector_position(start)
        end = first + count * FRAMES_PER_SECTOR
        wanted = SampleRange(first, SampleFramePosition(end))
        return self.read_portion(wanted, cancel, candidates=candidates)

    def read_portion(
        self,
        wanted: SampleRange,
        cancel: CancellationToken,
        *,
        candidates: bool,
    ) -> bytes | None:
        if not wanted.frames:
            raise ValueError("Saved audio requires a nonempty frame range")
        if not candidates and self.pending_checks(wanted):
            return None
        first, end = wanted.start, wanted.end
        audio = self.store._audio
        exact = self.store._exact.get((self.kind, self.track, wanted))
        if exact is not None:
            cancel.check()
            if candidates or exact.status == SavedReadStatus.ACCEPTED:
                return _read(audio, exact)
        selected = sorted(
            (
                block
                for block in self.store._by_track.get((self.kind, self.track), ())
                if block.source.start < end
                and block.source.end > first
                and (candidates or block.status == SavedReadStatus.ACCEPTED)
            ),
            key=lambda block: (
                block.status != SavedReadStatus.ACCEPTED,
                block.source.start,
            ),
        )
        output = bytearray()
        while first < end:
            cancel.check()
            block = next(
                (
                    item
                    for item in selected
                    if item.source.start <= first < item.source.end
                ),
                None,
            )
            if block is None:
                return None
            pcm = _read(audio, block)
            last = min(end, block.source.end)
            output.extend(
                pcm[(first - block.source.start) * 4 : (last - block.source.start) * 4]
            )
            first = last
        return bytes(output)

    def save(
        self,
        start: SectorAddress,
        pcm: bytes,
        cancel: CancellationToken,
        *,
        unresolved: tuple[SampleRange, ...] = (),
    ) -> None:
        cancel.check()
        if not pcm or len(pcm) % SECTOR_BYTES:
            raise ValueError("Saved read blocks require complete audio sectors")
        span = SampleRange(
            sector_position(start),
            SampleFramePosition(start * FRAMES_PER_SECTOR + len(pcm) // 4),
        )
        if any(
            not interval.frames
            or interval.start < span.start
            or interval.end > span.end
            for interval in unresolved
        ):
            raise ValueError("Unresolved audio lies outside its saved block")
        if not unresolved:
            self.save_confirmed((PcmBlock(span.start, pcm, observed=True),), cancel)
            return
        self.store._save_unconfirmed(
            SavedReadBlock(
                kind=self.kind,
                track=self.track,
                source=span,
                offset=0,
                sha256="",
                status=SavedReadStatus.CANDIDATE,
                unresolved=unresolved,
            ),
            pcm,
        )
