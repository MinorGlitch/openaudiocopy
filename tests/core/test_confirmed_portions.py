"""A finished recovery check retains its PCM before another read can begin."""

import random
from dataclasses import replace
from pathlib import Path

import pytest

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.devices import ReadBlock, ReadSession
from openaudiocopy.core.extraction.saved_audio import SavedAudio, SavedReadStatus
from openaudiocopy.core.extraction.secure.reader import SecureReader, SecureReadError
from openaudiocopy.core.models.disc import DiscLayout, DiscTrack
from openaudiocopy.core.models.measurements import ReadEffort
from openaudiocopy.core.models.operation import ReadPass
from openaudiocopy.core.models.recovery import (
    RecoveryProgress,
    RecoveryQuality,
    RecoveryReport,
    SecureSettings,
)
from openaudiocopy.core.models.units import (
    SampleFramePosition,
    SampleRange,
    SectorAddress,
    SectorCount,
)
from openaudiocopy.core.planning.plan import make_plan
from openaudiocopy.devices.virtual import MemoryPcm, VirtualDrive
from openaudiocopy.outputs.saved_audio import SavedAudioStore
from openaudiocopy.persistence.records import RecordCodec

LAYOUT = DiscLayout(
    "confirmed-portions",
    (DiscTrack(1, SectorAddress(0), SectorAddress(10)),),
    SectorAddress(10),
)
PCM = random.Random(1937).randbytes(10 * 2352)
DRIVE = VirtualDrive(LAYOUT, MemoryPcm(PCM))
AVAILABLE = SampleRange(SampleFramePosition(0), SampleFramePosition(10 * 588))
SOURCE = SampleRange(SampleFramePosition(4 * 588), SampleFramePosition(5 * 588))
SETTINGS = SecureSettings(quality=RecoveryQuality.HIGH, align_reads=False)


class ChangingDamage:
    def __init__(
        self,
        session: ReadSession,
        *,
        attempts: int = 0,
        contradiction: bool = False,
        unplaced_after: int | None = None,
    ) -> None:
        self.session = session
        self.layout = session.layout
        self.attempts = attempts
        self.contradiction = contradiction
        self.unplaced_after = unplaced_after

    def read(
        self,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
        *,
        bypass_cache: bool = False,
        c2: bool = False,
    ) -> ReadBlock:
        self.attempts += 1
        block = self.session.read(
            start, count, cancel, bypass_cache=bypass_cache, c2=c2
        )
        data = bytearray(block.pcm)
        # At16, frame100 is tied, while frame300 has nine agreeing originals.
        # At32, frame100 has24 agreements but frame300 is tied. The second check must
        # withdraw frame300 until the next round resolves the tie.
        damage_100 = self.attempts <= 16 and self.attempts % 2 == 1
        damage_300 = self.attempts <= 7 or 17 <= self.attempts <= 25
        damage_500 = False
        if self.contradiction:
            # The first majority is wrong; later originals establish a contrary
            # majority while frame500 remains tied through32. This incomplete
            # conflicting result must not mix with the earlier partial PCM.
            damage_300 = self.attempts <= 9
            damage_500 = self.attempts <= 32 and self.attempts % 2 == 1
        for frame, damaged in (
            (100, damage_100),
            (300, damage_300),
            (500, damage_500),
        ):
            if damaged:
                offset = (SOURCE.start + frame - start * 588) * 4
                data[offset : offset + 4] = b"\x01\x02\x03\x04"
        if self.unplaced_after is not None and self.attempts > self.unplaced_after:
            first = (SOURCE.start + 300 - start * 588) * 4
            data[first:] = random.Random(self.attempts + 441).randbytes(
                len(data) - first
            )
        return replace(block, pcm=bytes(data))


@pytest.mark.parametrize("persist", [False, True])
def test_latest_check_must_confirm_all_audio(tmp_path: Path, persist: bool) -> None:
    plan = make_plan(DRIVE.info, LAYOUT, [1], {}, tmp_path)
    store = SavedAudioStore.create(plan, tmp_path) if persist else None
    with DRIVE.open(LAYOUT.media_id) as native:
        session = ChangingDamage(native)
        reader = SecureReader(
            session,
            DRIVE.info,
            AVAILABLE,
            SETTINGS,
            saved=store.reading(ReadPass.COPY, 1) if store is not None else None,
        )
        result = reader.read(SectorAddress(4), SectorCount(1), CancellationToken())
    assert session.attempts == reader.report.attempts == 48
    assert result.pcm == PCM[4 * 2352 : 5 * 2352]
    assert not result.fresh and result.acquisition_id is None
    if store is not None:
        assert not store.snapshot().attempts


@pytest.mark.parametrize("persist", [False, True])
@pytest.mark.parametrize("unplaced", [False, True])
def test_contradiction_clears_current_parts_before_continuing(
    tmp_path: Path, persist: bool, unplaced: bool
) -> None:
    plan = make_plan(DRIVE.info, LAYOUT, [1], {}, tmp_path)
    store = SavedAudioStore.create(plan, tmp_path) if persist else None
    conflicts: list[RecoveryProgress] = []

    def progress(event: RecoveryProgress) -> None:
        if event.attempt != 32:
            return
        conflicts.append(event)
        assert event.unresolved_frames == SOURCE.frames
        if store is not None:
            saved = store.reading(ReadPass.COPY, 1)
            assert not saved.accepted_portions(SOURCE, CancellationToken())
            pending = store.snapshot().attempts[0]
            assert pending.attempts == len(pending.observations) == 32

    with DRIVE.open(LAYOUT.media_id) as native:
        session = ChangingDamage(
            native, contradiction=True, unplaced_after=32 if unplaced else None
        )
        reader = SecureReader(
            session,
            DRIVE.info,
            AVAILABLE,
            SETTINGS,
            progress=progress,
            saved=store.reading(ReadPass.COPY, 1) if store is not None else None,
        )
        if unplaced:
            with pytest.raises(SecureReadError):
                reader.read(SectorAddress(4), SectorCount(1), CancellationToken())
        else:
            result = reader.read(SectorAddress(4), SectorCount(1), CancellationToken())
            assert result.pcm == PCM[4 * 2352 : 5 * 2352]

    assert len(conflicts) == 1
    assert session.attempts == reader.report.attempts == (64 if unplaced else 48)
    if unplaced:
        assert any(
            span.start <= SOURCE.start + 300 < span.end
            for span in reader.report.unresolved_ranges
        )
    else:
        assert not reader.report.unresolved_ranges
    if store is not None:
        portions = store.reading(ReadPass.COPY, 1).accepted_portions(
            SOURCE, CancellationToken()
        )
        assert all(
            part.pcm == PCM[part.start * 4 : (part.start + part.frames) * 4]
            for part in portions
        )


@pytest.mark.parametrize("raise_on_cancel", [False, True])
def test_retention_precedes_callbacks_and_survives_restart(
    tmp_path: Path, raise_on_cancel: bool
) -> None:
    plan = make_plan(DRIVE.info, LAYOUT, [1], {}, tmp_path)
    store = SavedAudioStore.create(plan, tmp_path)
    cancel = CancellationToken()

    def progress(result: RecoveryProgress) -> None:
        if result.attempt == 16:
            cancel.cancel()
            if raise_on_cancel:
                cancel.check()

    with DRIVE.open(LAYOUT.media_id) as native:
        session = ChangingDamage(native)
        reader = SecureReader(
            session,
            DRIVE.info,
            AVAILABLE,
            SETTINGS,
            progress=progress,
            saved=store.reading(ReadPass.COPY, 1),
        )
        with pytest.raises(JobCancelled):
            reader.read(SectorAddress(4), SectorCount(1), cancel)
    codec = RecordCodec(SavedAudio)
    snapshot = codec.decode(codec.encode(store.snapshot()), SavedAudio)
    reopened = SavedAudioStore.reopen(snapshot, plan, CancellationToken())
    saved = reopened.reading(ReadPass.COPY, 1)
    assert (
        sum(
            part.frames for part in saved.accepted_portions(SOURCE, CancellationToken())
        )
        == 587
    )
    assert snapshot.attempts[0].attempts == 16
    with DRIVE.open(LAYOUT.media_id) as native:
        session = ChangingDamage(native, attempts=16)
        retry = SecureReader(session, DRIVE.info, AVAILABLE, SETTINGS, saved=saved)
        result = retry.read(SectorAddress(4), SectorCount(1), CancellationToken())
    assert session.attempts == 48
    assert retry.report.attempts == 32
    assert result.pcm == PCM[4 * 2352 : 5 * 2352]
    assert not reopened.snapshot().attempts


def test_checkpoint_cancellation_retains_the_finished_check(tmp_path: Path) -> None:
    plan = make_plan(DRIVE.info, LAYOUT, [1], {}, tmp_path)
    store = SavedAudioStore.create(plan, tmp_path)
    cancel = CancellationToken()
    completed_read_callbacks = 0

    def checkpoint(report: RecoveryReport, effort: ReadEffort, seconds: float) -> None:
        nonlocal completed_read_callbacks
        if report.attempts == 16 and report.independent_reads == 16:
            completed_read_callbacks += 1
        # The first callback retains raw read16. The second records its finished
        # comparison, immediately before the accepted portions are persisted.
        if completed_read_callbacks == 2:
            cancel.cancel()
            cancel.check()

    with DRIVE.open(LAYOUT.media_id) as native:
        session = ChangingDamage(native)
        reader = SecureReader(
            session,
            DRIVE.info,
            AVAILABLE,
            SETTINGS,
            checkpoint=checkpoint,
            saved=store.reading(ReadPass.COPY, 1),
        )
        with pytest.raises(JobCancelled):
            reader.read(SectorAddress(4), SectorCount(1), cancel)

    snapshot = store.snapshot()
    assert session.attempts == snapshot.attempts[0].attempts == 16
    reopened = SavedAudioStore.reopen(snapshot, plan, CancellationToken())
    saved = reopened.reading(ReadPass.COPY, 1)
    portions = saved.accepted_portions(SOURCE, CancellationToken())
    assert sum(part.frames for part in portions) == 587
    with DRIVE.open(LAYOUT.media_id) as native:
        session = ChangingDamage(native, attempts=16)
        retry = SecureReader(session, DRIVE.info, AVAILABLE, SETTINGS, saved=saved)
        result = retry.read(SectorAddress(4), SectorCount(1), CancellationToken())

    assert session.attempts == 48
    assert retry.report.attempts == 32
    assert result.pcm == PCM[4 * 2352 : 5 * 2352]


def test_first_published_portion_already_has_its_original_read_quota(
    tmp_path: Path,
) -> None:
    plan = make_plan(DRIVE.info, LAYOUT, [1], {}, tmp_path)
    store = SavedAudioStore.create(plan, tmp_path)
    published: list[SavedAudio] = []

    def capture_publication() -> None:
        snapshot = store.snapshot()
        if published or not snapshot.blocks:
            return
        # Preserve the durable snapshot at the first accepted-portion commit.
        # The later reader finally block must not repair this captured state.
        frozen = tmp_path / "published.pcm"
        frozen.write_bytes(snapshot.path.read_bytes())
        info = frozen.stat()
        published.append(
            replace(snapshot, path=frozen, device=info.st_dev, inode=info.st_ino)
        )

    store.changed = capture_publication
    with DRIVE.open(LAYOUT.media_id) as native:
        session = ChangingDamage(native)
        reader = SecureReader(
            session,
            DRIVE.info,
            AVAILABLE,
            SETTINGS,
            saved=store.reading(ReadPass.COPY, 1),
        )
        reader.read(SectorAddress(4), SectorCount(1), CancellationToken())

    assert len(published) == 1
    snapshot = published[0]
    assert len(snapshot.attempts) == 1
    assert snapshot.attempts[0].attempts == 16
    assert len(snapshot.attempts[0].observations) == 16
    reopened = SavedAudioStore.reopen(snapshot, plan, CancellationToken())
    saved = reopened.reading(ReadPass.COPY, 1)
    with DRIVE.open(LAYOUT.media_id) as native:
        session = ChangingDamage(native, attempts=16)
        retry = SecureReader(session, DRIVE.info, AVAILABLE, SETTINGS, saved=saved)
        result = retry.read(SectorAddress(4), SectorCount(1), CancellationToken())

    # Finish the interrupted comparison from its sixteen saved originals before
    # reading again. The tied second round must not reuse the earlier majority.
    assert snapshot.attempts[0].check_after_reads == 16
    assert session.attempts == 48
    assert retry.report.attempts == 32
    assert result.pcm == PCM[4 * 2352 : 5 * 2352]


@pytest.mark.parametrize("before_invalidation", [False, True])
def test_resume_cannot_reuse_audio_contradicted_by_a_finished_check(
    tmp_path: Path,
    before_invalidation: bool,
) -> None:
    plan = make_plan(DRIVE.info, LAYOUT, [1], {}, tmp_path)
    store = SavedAudioStore.create(plan, tmp_path)
    saved = store.reading(ReadPass.COPY, 1)
    saved.save(SectorAddress(2), PCM[2 * 2352 : 3 * 2352], CancellationToken())
    intermediate: list[SavedAudio] = []

    def published() -> None:
        snapshot = store.snapshot()
        if any(attempt.attempts == 32 for attempt in snapshot.attempts) and any(
            block.status == SavedReadStatus.ACCEPTED
            and block.source.start < SOURCE.end
            and block.source.end > SOURCE.start
            for block in snapshot.blocks
        ):
            intermediate.append(snapshot)

    store.changed = published
    cancel = CancellationToken()

    def stop_after_invalidation(event: RecoveryProgress) -> None:
        if event.attempt == 32:
            cancel.cancel()
            cancel.check()

    with DRIVE.open(LAYOUT.media_id) as native:
        session = ChangingDamage(native, contradiction=True)
        reader = SecureReader(
            session,
            DRIVE.info,
            AVAILABLE,
            SETTINGS,
            saved=saved,
            progress=stop_after_invalidation,
        )
        with pytest.raises(JobCancelled):
            reader.read(SectorAddress(4), SectorCount(1), cancel)
    assert session.attempts == 32
    assert not saved.accepted_portions(SOURCE, CancellationToken())
    assert (
        saved.accepted(SectorAddress(2), SectorCount(1), CancellationToken())
        == PCM[2 * 2352 : 3 * 2352]
    )

    codec = RecordCodec(SavedAudio)
    assert len(intermediate) == 1
    snapshot = intermediate[0] if before_invalidation else store.snapshot()
    snapshot = codec.decode(codec.encode(snapshot), SavedAudio)
    reopened = SavedAudioStore.reopen(snapshot, plan, CancellationToken())

    with DRIVE.open(LAYOUT.media_id) as native:
        session = ChangingDamage(
            native, attempts=32, contradiction=True, unplaced_after=32
        )
        retry = SecureReader(
            session,
            DRIVE.info,
            AVAILABLE,
            SETTINGS,
            saved=reopened.reading(ReadPass.COPY, 1),
        )
        with pytest.raises(SecureReadError):
            retry.read(SectorAddress(4), SectorCount(1), CancellationToken())

    assert session.attempts == 64
    assert retry.report.attempts == 32
    assert any(
        span.start <= SOURCE.start + 300 < span.end
        for span in retry.report.unresolved_ranges
    )
    portions = reopened.reading(ReadPass.COPY, 1).accepted_portions(
        SOURCE, CancellationToken()
    )
    assert all(
        part.pcm == PCM[part.start * 4 : (part.start + part.frames) * 4]
        for part in portions
    )


def test_resume_finishes_an_acquired_round_before_another_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan = make_plan(DRIVE.info, LAYOUT, [1], {}, tmp_path)
    store = SavedAudioStore.create(plan, tmp_path)
    cancel = CancellationToken()

    def checkpoint(report: RecoveryReport, effort: ReadEffort, seconds: float) -> None:
        # Stop after the 32nd packet is retained, before its scheduled comparison.
        if report.attempts == 32 and report.independent_reads == 32:
            cancel.cancel()
            cancel.check()

    with DRIVE.open(LAYOUT.media_id) as native:
        session = ChangingDamage(native, contradiction=True)
        reader = SecureReader(
            session,
            DRIVE.info,
            AVAILABLE,
            SETTINGS,
            checkpoint=checkpoint,
            saved=store.reading(ReadPass.COPY, 1),
        )
        with pytest.raises(JobCancelled):
            reader.read(SectorAddress(4), SectorCount(1), cancel)

    snapshot = store.snapshot()
    assert snapshot.attempts[0].attempts == 32
    assert len(snapshot.attempts[0].observations) == 32
    assert snapshot.attempts[0].check_after_reads == 32
    reopened = SavedAudioStore.reopen(snapshot, plan, CancellationToken())
    saved = reopened.reading(ReadPass.COPY, 1)

    with DRIVE.open(LAYOUT.media_id) as native:
        original_read = native.read
        calls: list[int] = []

        def checked_read(
            start: SectorAddress,
            count: SectorCount,
            cancel: CancellationToken,
            *,
            bypass_cache: bool = False,
            c2: bool = False,
        ) -> ReadBlock:
            if not calls:
                # The due comparison must remove its contradicted acceptance
                # before recovery starts spending the remaining32 attempts.
                assert not saved.accepted_portions(SOURCE, CancellationToken())
            calls.append(int(start))
            return original_read(start, count, cancel, bypass_cache=bypass_cache, c2=c2)

        monkeypatch.setattr(native, "read", checked_read)
        session = ChangingDamage(
            native, attempts=32, contradiction=True, unplaced_after=32
        )
        retry = SecureReader(session, DRIVE.info, AVAILABLE, SETTINGS, saved=saved)
        with pytest.raises(SecureReadError):
            retry.read(SectorAddress(4), SectorCount(1), CancellationToken())

    assert session.attempts == 64
    assert len(calls) == retry.report.attempts == 32
    assert any(
        span.start <= SOURCE.start + 300 < span.end
        for span in retry.report.unresolved_ranges
    )
    portions = saved.accepted_portions(SOURCE, CancellationToken())
    assert all(
        part.pcm == PCM[part.start * 4 : (part.start + part.frames) * 4]
        for part in portions
    )


@pytest.mark.parametrize("interrupt_publication", [False, True])
def test_post_invalidation_snapshot_does_not_reaccept_the_rejected_round(
    tmp_path: Path, interrupt_publication: bool
) -> None:
    plan = make_plan(DRIVE.info, LAYOUT, [1], {}, tmp_path)
    store = SavedAudioStore.create(plan, tmp_path)
    published: list[SavedAudio] = []

    def capture_invalidation() -> None:
        snapshot = store.snapshot()
        if published or not snapshot.attempts or snapshot.attempts[0].attempts != 32:
            return
        if any(
            block.status == SavedReadStatus.ACCEPTED
            and block.source.start < SOURCE.end
            and block.source.end > SOURCE.start
            for block in snapshot.blocks
        ):
            return
        frozen = tmp_path / "invalidated.pcm"
        frozen.write_bytes(snapshot.path.read_bytes())
        info = frozen.stat()
        published.append(
            replace(snapshot, path=frozen, device=info.st_dev, inode=info.st_ino)
        )
        if interrupt_publication:
            raise OSError("Interrupted invalidation publication")

    store.changed = capture_invalidation
    with DRIVE.open(LAYOUT.media_id) as native:
        session = ChangingDamage(native, contradiction=True)
        reader = SecureReader(
            session,
            DRIVE.info,
            AVAILABLE,
            SETTINGS,
            saved=store.reading(ReadPass.COPY, 1),
        )
        if interrupt_publication:
            with pytest.raises(OSError, match="Interrupted invalidation"):
                reader.read(SectorAddress(4), SectorCount(1), CancellationToken())
            assert session.attempts == 32
            assert store.snapshot().attempts[0].check_after_reads is None
        else:
            result = reader.read(SectorAddress(4), SectorCount(1), CancellationToken())
            assert session.attempts == 48
            assert result.pcm == PCM[4 * 2352 : 5 * 2352]

    assert len(published) == 1
    snapshot = published[0]
    assert snapshot.attempts[0].check_after_reads is None
    assert len(snapshot.attempts[0].observations) == 32
    reopened = SavedAudioStore.reopen(snapshot, plan, CancellationToken())
    with DRIVE.open(LAYOUT.media_id) as native:
        session = ChangingDamage(
            native, attempts=32, contradiction=True, unplaced_after=32
        )
        retry = SecureReader(
            session,
            DRIVE.info,
            AVAILABLE,
            SETTINGS,
            saved=reopened.reading(ReadPass.COPY, 1),
        )
        with pytest.raises(SecureReadError):
            retry.read(SectorAddress(4), SectorCount(1), CancellationToken())

    assert session.attempts == 64
    assert retry.report.attempts == 32
    assert any(
        span.start <= SOURCE.start + 300 < span.end
        for span in retry.report.unresolved_ranges
    )
