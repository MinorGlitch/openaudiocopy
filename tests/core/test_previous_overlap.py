"""Later independent overlap cannot leave contradicted delivered PCM reusable."""

import random
import wave
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path

import pytest
from recovery.jobs import resume_job, start_job

from openaudiocopy.application.recovery.candidates import CandidateReader
from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.devices import (
    GroupReadSession,
    ReadBlock,
    ReadRequest,
    ReadSession,
)
from openaudiocopy.core.extraction.saved_audio import (
    MAX_PREVIOUS_ATTEMPTS,
    PreviousRead,
    ReadWork,
    SavedAudio,
    UnresolvedRead,
)
from openaudiocopy.core.extraction.secure.overlap import (
    OverlapResult,
    PreviousOverlap,
    PreviousReadLimit,
)
from openaudiocopy.core.extraction.secure.reader import SecureReader, SecureReadError
from openaudiocopy.core.jobs.model import JobPhase
from openaudiocopy.core.jobs.runner import ExtractionJob
from openaudiocopy.core.models.disc import DiscLayout, DiscTrack
from openaudiocopy.core.models.operation import ReadPass
from openaudiocopy.core.models.recovery import (
    ReadMode,
    ReadObservation,
    RecoveryQuality,
    SecureSettings,
)
from openaudiocopy.core.models.units import (
    SampleFramePosition,
    SampleRange,
    SectorAddress,
    SectorCount,
)
from openaudiocopy.core.planning.plan import (
    ExtractionPlan,
    ExtractionSettings,
    make_plan,
)
from openaudiocopy.devices.virtual import MemoryPcm, VirtualDrive
from openaudiocopy.outputs.saved_audio import SavedAudioStore
from openaudiocopy.persistence.records import RecordCodec

PCM = random.Random(4812).randbytes(30 * 2352)
OLD = 15 * 588 + 100
NEXT = 16 * 588 + 100
LAYOUT = DiscLayout(
    "later-overlap",
    (
        DiscTrack(1, SectorAddress(0), SectorAddress(10)),
        DiscTrack(2, SectorAddress(10), SectorAddress(24)),
    ),
    SectorAddress(24),
)
TAIL = SampleRange(SampleFramePosition(15 * 588), SampleFramePosition(16 * 588))
AVAILABLE = SampleRange(SampleFramePosition(0), SampleFramePosition(24 * 588))
SETTINGS = SecureSettings(quality=RecoveryQuality.MEDIUM, align_reads=False)


class OverlapSession:
    def __init__(self, inner: ReadSession, owner: OverlapDrive) -> None:
        self.inner, self.owner, self.layout = inner, owner, inner.layout
        self.sweep = 0

    @property
    def group_read_limit(self) -> int:
        assert isinstance(self.inner, GroupReadSession)
        return self.inner.group_read_limit

    def read(
        self,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
        *,
        bypass_cache: bool = False,
        c2: bool = False,
    ) -> ReadBlock:
        block = self.inner.read(start, count, cancel, bypass_cache=bypass_cache, c2=c2)
        self.owner.originals.append(block)
        if len(self.owner.originals) == self.owner.cancel_after:
            cancel.cancel()
        return block

    def read_group(
        self,
        requests: tuple[ReadRequest, ...],
        cancel: CancellationToken,
        *,
        before_read: Callable[[int], None],
        received: Callable[[int, ReadBlock], None],
        bypass_cache: bool = False,
        c2: bool = False,
    ) -> None:
        assert isinstance(self.inner, GroupReadSession)
        self.sweep += 1

        def collect(index: int, block: ReadBlock) -> None:
            pcm = bytearray(block.pcm)
            frame = None
            if index == 0:
                frame = OLD
            elif index == 1 and self.sweep == 1 and self.owner.damage_next:
                frame = NEXT
            if frame is not None:
                offset = (frame - block.start * 588) * 4
                assert 0 <= offset < len(pcm)
                pcm[offset] ^= 0x55
            block = replace(block, pcm=bytes(pcm))
            self.owner.originals.append(block)
            received(index, block)

        self.inner.read_group(
            requests,
            cancel,
            before_read=before_read,
            received=collect,
            bypass_cache=bypass_cache,
            c2=c2,
        )


class OverlapDrive(VirtualDrive):
    def __init__(
        self, cancel_after: int | None = None, *, damage_next: bool = True
    ) -> None:
        self.damage_next = damage_next
        super().__init__(LAYOUT, MemoryPcm(PCM))
        self.originals: list[ReadBlock] = []
        self.cancel_after = cancel_after

    @contextmanager
    def open(
        self,
        media_id: str,
        *,
        cancel: CancellationToken | None = None,
    ) -> Iterator[ReadSession]:
        with super().open(media_id, cancel=cancel) as session:
            yield OverlapSession(session, self)


def plan_at(drive: VirtualDrive, directory: Path) -> ExtractionPlan:
    return make_plan(
        drive.info,
        LAYOUT,
        [2],
        {},
        directory,
        ExtractionSettings(
            read_sectors=SectorCount(6),
            read_mode=ReadMode.SECURE,
            secure=SETTINGS,
            use_accuraterip=False,
            use_ctdb=False,
        ),
    )


def test_later_overlap_is_recovered_before_actual_publication(
    tmp_path: Path,
) -> None:
    drive = OverlapDrive()
    plan = plan_at(drive, tmp_path)
    result = start_job(plan, drive, CancellationToken())

    assert result.phase == JobPhase.COMPLETED, result.failure
    with wave.open(str(result.outputs[0].path), "rb") as stream:
        assert stream.readframes(stream.getnframes()) == PCM[10 * 2352 : 24 * 2352]
    assert (
        SampleRange(SampleFramePosition(OLD), SampleFramePosition(OLD + 1))
        in result.tracks[0].recovery.conflicting_read_ranges
    )
    assert result.tracks[0].recovery.reused_frames >= 5 * 588


@pytest.mark.parametrize("candidate", (False, True))
def test_cancelled_history_is_audited_before_any_saved_prefix_reuse(
    tmp_path: Path, candidate: bool
) -> None:
    drive = OverlapDrive(cancel_after=20)
    plan = plan_at(drive, tmp_path)
    store = SavedAudioStore.create(plan, tmp_path)
    cancelled = ExtractionJob(plan, drive, CancellationToken(), saved_audio=store).run()
    assert cancelled.phase == JobPhase.CANCELLED
    assert cancelled.saved_audio is not None
    codec = RecordCodec(SavedAudio)
    snapshot = codec.decode(codec.encode(cancelled.saved_audio), SavedAudio)
    assert snapshot.previous_read is not None
    assert snapshot.previous_read.attempts >= len(snapshot.previous_read.observations)
    saved = SavedAudioStore(snapshot).reading(ReadPass.COPY, 2)
    assert (
        saved.accepted(SectorAddress(10), SectorCount(6), CancellationToken())
        != PCM[10 * 2352 : 16 * 2352]
    )

    clean = VirtualDrive(LAYOUT, MemoryPcm(PCM))
    with clean.open(LAYOUT.media_id) as session:
        reader = SecureReader(session, clean.info, AVAILABLE, SETTINGS, saved=saved)
        selected = CandidateReader(reader, saved, align=False) if candidate else reader
        with pytest.raises(SecureReadError):
            selected.read(SectorAddress(10), SectorCount(6), CancellationToken())

    assert (
        saved.accepted(SectorAddress(15), SectorCount(1), CancellationToken()) is None
    )
    assert (
        saved.accepted(SectorAddress(10), SectorCount(5), CancellationToken())
        == PCM[10 * 2352 : 15 * 2352]
    )
    assert saved.previous(TAIL, LAYOUT.media_id, CancellationToken()) is not None


def packet(identifier: int, *, wrong: bool = False, c2: bool = False) -> ReadBlock:
    pcm = bytearray(PCM[14 * 2352 : 18 * 2352])
    offset = (OLD - 14 * 588) * 4
    if wrong:
        pcm[offset] ^= 0x55
    flags = None
    if c2:
        flags = bytearray(len(pcm) // 4)
        flags[OLD - 14 * 588] = 0xF
        flags = bytes(flags)
    return ReadBlock(
        LAYOUT.media_id, SectorAddress(14), bytes(pcm), identifier, True, flags
    )


def context() -> PreviousOverlap:
    blocks = tuple(packet(i, wrong=True) for i in range(1, 4))
    pcm = blocks[0].pcm[2352:4704]
    return PreviousOverlap(
        PreviousRead(TAIL, pcm, 3, blocks, completed_read_count=3), frozenset({1, 2, 3})
    )


def test_overlap_does_not_count_replayed_group_members_twice() -> None:
    state = context()
    for _ in range(8):
        state.received(packet(1), collected=True)
    assert len(state.previous.observations) == state.previous.attempts == 3
    assert state.check(CancellationToken()) == OverlapResult.UNCHANGED


def test_distinct_equal_originals_remain_distinct_votes() -> None:
    state = context()
    for identifier in range(4, 10):
        state.started(ReadRequest(SectorAddress(14), SectorCount(4)))
        state.received(packet(identifier))
    assert len(state.previous.observations) == state.previous.attempts == 9
    assert state.check(CancellationToken()) != OverlapResult.UNCHANGED


@pytest.mark.parametrize("count", (1, 3, 5))
def test_later_disagreement_requires_recovery_before_accepting_the_old_tail(
    count: int,
) -> None:
    state = context()
    for identifier in range(4, 4 + count):
        state.started(ReadRequest(SectorAddress(14), SectorCount(4)))
        state.received(packet(identifier))

    assert state.check(CancellationToken()) != OverlapResult.UNCHANGED


def test_later_disagreement_keeps_audio_that_still_passes_recovery() -> None:
    state = context()
    for identifier in range(4, 7):
        state.started(ReadRequest(SectorAddress(14), SectorCount(4)))
        state.received(packet(identifier, wrong=True))
    state.started(ReadRequest(SectorAddress(14), SectorCount(4)))
    state.received(packet(7))

    # This checks continued support, not correctness against unavailable audio.
    # Six identical originals still meet the existing recovery requirements.
    assert state.check(CancellationToken()) == OverlapResult.UNCHANGED
    assert state.conflicting_ranges == (
        SampleRange(SampleFramePosition(100), SampleFramePosition(101)),
    )


def test_later_disagreement_is_revisited_before_wav_publication(tmp_path: Path) -> None:
    drive = OverlapDrive(damage_next=False)
    result = start_job(plan_at(drive, tmp_path), drive, CancellationToken())

    assert result.phase == JobPhase.COMPLETED, result.failure
    with wave.open(str(result.outputs[0].path), "rb") as stream:
        assert stream.readframes(stream.getnframes()) == PCM[10 * 2352 : 24 * 2352]
    assert result.tracks[0].recovery.conflicting_read_ranges == (
        SampleRange(SampleFramePosition(OLD), SampleFramePosition(OLD + 1)),
    )


def test_preparation_invalidation_does_not_skip_the_unstarted_request(
    tmp_path: Path,
) -> None:
    drive = VirtualDrive(LAYOUT, MemoryPcm(PCM))
    store = SavedAudioStore.create(plan_at(drive, tmp_path), tmp_path)
    saved = store.reading(ReadPass.COPY, 2)
    token = CancellationToken()
    state = context()
    state.started(ReadRequest(SectorAddress(14), SectorCount(4)))
    state.received(packet(4))
    saved.save(SectorAddress(15), state.previous.pcm, token)
    saved.save_work(ReadWork(source=TAIL, attempts=3), token)
    saved.save_previous_read(state.previous, token)

    with drive.open(LAYOUT.media_id) as session:
        reader = SecureReader(
            session,
            drive.info,
            AVAILABLE,
            replace(SETTINGS, quality=RecoveryQuality.LOW),
            saved=saved,
        )
        reader.prepare(
            SampleRange(SampleFramePosition(16 * 588), SampleFramePosition(24 * 588)),
            token,
            lambda _: None,
        )

    assert saved.accepted(SectorAddress(15), SectorCount(1), token) is None
    assert (
        saved.accepted(SectorAddress(16), SectorCount(8), token)
        == PCM[16 * 2352 : 24 * 2352]
    )


@pytest.mark.parametrize("count", (1, 5, 8))
def test_flagged_overlap_never_invalidates_prior_pcm(count: int) -> None:
    state = context()
    for identifier in range(4, 4 + count):
        state.started(ReadRequest(SectorAddress(14), SectorCount(4)))
        state.received(packet(identifier, c2=True))
    assert state.check(CancellationToken()) == OverlapResult.UNCHANGED


def test_stored_packet_reuse_preserves_acquisition_entries(tmp_path: Path) -> None:
    drive = VirtualDrive(LAYOUT, MemoryPcm(PCM))
    store = SavedAudioStore.create(plan_at(drive, tmp_path), tmp_path)
    saved = store.reading(ReadPass.COPY, 2)
    state = context()
    saved.save_work(ReadWork(source=TAIL, attempts=3), CancellationToken())
    saved.failed(
        UnresolvedRead(TAIL, 3, state.previous.observations, (TAIL,), recovering=True),
        CancellationToken(),
    )
    before = store.snapshot().size
    saved.save_previous_read(state.previous, CancellationToken())
    snapshot = store.snapshot()
    assert snapshot.size == before + 2352
    assert snapshot.previous_read is not None
    assert len(snapshot.previous_read.observations) == 3
    restored = saved.previous_read(LAYOUT.media_id, CancellationToken())
    assert restored is not None
    assert tuple(b.acquisition_id for b in restored.observations) == (1, 2, 3)
    assert tuple(b.pcm for b in restored.observations) == tuple(
        b.pcm for b in state.previous.observations
    )


def test_resume_revisits_invalidated_tail_without_resetting_its_history(
    tmp_path: Path,
) -> None:
    drive = OverlapDrive(cancel_after=23)
    plan = plan_at(drive, tmp_path)
    cancelled = start_job(plan, drive, CancellationToken())
    assert cancelled.phase == JobPhase.CANCELLED
    clean = VirtualDrive(LAYOUT, MemoryPcm(PCM))
    completed = resume_job(
        plan, clean, RecoveryQuality.HIGH, CancellationToken(), lambda _: None
    )
    assert completed.result.phase == JobPhase.COMPLETED
    files = list(tmp_path.rglob("*.wav"))
    assert len(files) == 1
    with wave.open(str(files[0]), "rb") as stream:
        actual = stream.readframes(stream.getnframes())
    assert actual == PCM[10 * 2352 : 24 * 2352]
    # The predecessor was reconstructed from the same spent history. Resume
    # does not replay its saved packets as fresh transport acquisitions.
    report = completed.result.tracks[0].passes[0].recovery
    assert report.reused_frames >= 5 * 588


@pytest.mark.parametrize("interruption", (1, 2, 3))
def test_interrupted_invalidation_never_exposes_old_tail_as_accepted(
    tmp_path: Path,
    interruption: int,
) -> None:
    drive = VirtualDrive(LAYOUT, MemoryPcm(PCM))
    store = SavedAudioStore.create(plan_at(drive, tmp_path), tmp_path)
    saved = store.reading(ReadPass.COPY, 2)
    state = context()
    saved.save(SectorAddress(15), state.previous.pcm, CancellationToken())
    for identifier in range(4, 12):
        state.started(ReadRequest(SectorAddress(14), SectorCount(4)))
        state.received(packet(identifier))
    saved.save_work(ReadWork(source=TAIL, attempts=3), CancellationToken())
    saved.save_previous_read(state.previous, CancellationToken())
    publications = 0

    def stopped_publication() -> None:
        nonlocal publications
        publications += 1
        if publications == interruption:
            raise OSError("Interrupted manifest publication")

    store.changed = stopped_publication
    with drive.open(LAYOUT.media_id) as session:
        reader = SecureReader(session, drive.info, AVAILABLE, SETTINGS, saved=saved)
        with pytest.raises(OSError, match="Interrupted manifest"):
            reader.check_saved_audio(TAIL, CancellationToken())
    codec = RecordCodec(SavedAudio)
    snapshot = codec.decode(codec.encode(store.snapshot()), SavedAudio)
    restored = SavedAudioStore(snapshot).reading(ReadPass.COPY, 2)

    with drive.open(LAYOUT.media_id) as session:
        reader = SecureReader(session, drive.info, AVAILABLE, SETTINGS, saved=restored)
        if interruption < 3:
            with pytest.raises(SecureReadError):
                reader.check_saved_audio(TAIL, CancellationToken())
        else:
            reader.check_saved_audio(TAIL, CancellationToken())
    accepted = restored.accepted(SectorAddress(15), SectorCount(1), CancellationToken())
    assert accepted is None or accepted == PCM[15 * 2352 : 16 * 2352]


def test_c2_elsewhere_does_not_hide_a_clean_overlap_contradiction() -> None:
    state = context()
    for identifier in range(4, 12):
        block = packet(identifier)
        flags = bytearray(len(block.pcm) // 4)
        flags[OLD - block.start * 588 + 10] = 0xF
        state.started(ReadRequest(block.start, SectorCount(4)))
        state.received(replace(block, c2_masks=bytes(flags)))
    assert state.check(CancellationToken()) != OverlapResult.UNCHANGED


def test_clean_jobs_retain_resume_history_without_duplicate_saved_bytes(
    tmp_path: Path,
) -> None:
    drive = VirtualDrive(LAYOUT, MemoryPcm(PCM))
    plan = plan_at(drive, tmp_path)
    store = SavedAudioStore.create(plan, tmp_path)
    result = ExtractionJob(plan, drive, CancellationToken(), saved_audio=store).run()
    assert result.phase == JobPhase.COMPLETED
    snapshot = store.snapshot()
    assert snapshot.previous_read is not None
    assert snapshot.previous_read.completed_read_count == 2
    saved = store.reading(ReadPass.COPY, 2)
    previous = saved.previous_read(LAYOUT.media_id, CancellationToken())
    assert previous is not None
    assert previous.pcm == PCM[23 * 2352 : 24 * 2352]

    # Restart needs the last clean originals, even without a progress callback.
    # Saving that same context again must reuse its immutable PCM records.
    saved.save_previous_read(previous, CancellationToken())
    assert store.snapshot().size == snapshot.size


@pytest.mark.parametrize(
    "invalid", ("partial", "attempts", "empty", "nonfresh", "oversized")
)
def test_previous_history_rejects_unbounded_or_malformed_records(invalid: str) -> None:
    previous = context().previous
    source, attempts, originals = (
        previous.source,
        previous.attempts,
        previous.observations,
    )
    if invalid == "partial":
        source = SampleRange(TAIL.start, SampleFramePosition(TAIL.end - 1))
    elif invalid == "attempts":
        attempts = 2
    elif invalid == "empty":
        originals = ()
    elif invalid == "nonfresh":
        originals = (replace(packet(1), fresh=False),)
    else:
        attempts = MAX_PREVIOUS_ATTEMPTS + 1
    with pytest.raises(ValueError):
        replace(previous, source=source, attempts=attempts, observations=originals)


def test_context_limit_retains_every_original_before_refusing_more_reads() -> None:
    previous = context().previous
    originals = tuple(
        replace(previous.observations[0], acquisition_id=index + 1)
        for index in range(MAX_PREVIOUS_ATTEMPTS)
    )
    state = PreviousOverlap(
        replace(previous, attempts=MAX_PREVIOUS_ATTEMPTS, observations=originals)
    )
    with pytest.raises(PreviousReadLimit):
        state.started(ReadRequest(SectorAddress(14), SectorCount(4)))
    assert state.previous.observations == originals
    assert state.previous.attempts == MAX_PREVIOUS_ATTEMPTS


def test_cancelled_completed_clean_cycle_keeps_tail_originals_and_exact_reuse(
    tmp_path: Path,
) -> None:
    drive = VirtualDrive(LAYOUT, MemoryPcm(PCM))
    store = SavedAudioStore.create(plan_at(drive, tmp_path), tmp_path)
    saved = store.reading(ReadPass.COPY, 2)
    token = CancellationToken()

    def cancel_completed(observation: ReadObservation) -> None:
        if observation.accepted:
            token.cancel()
            token.check()

    with drive.open(LAYOUT.media_id) as session:
        reader = SecureReader(
            session,
            drive.info,
            AVAILABLE,
            SETTINGS,
            saved=saved,
            observe=cancel_completed,
        )
        with pytest.raises(JobCancelled):
            reader.read(SectorAddress(10), SectorCount(6), token)
    snapshot = store.snapshot()
    assert snapshot.previous_read is not None
    assert snapshot.previous_read.attempts == 2
    assert len(snapshot.previous_read.observations) == 2
    assert not snapshot.attempts

    with drive.open(LAYOUT.media_id) as session:
        reader = SecureReader(session, drive.info, AVAILABLE, SETTINGS, saved=saved)
        block = reader.read(SectorAddress(10), SectorCount(6), CancellationToken())
    assert block.pcm == PCM[10 * 2352 : 16 * 2352]
    assert reader.report.attempts == 0


def test_context_capacity_stops_before_charging_an_unissued_packet(
    tmp_path: Path,
) -> None:
    drive = VirtualDrive(LAYOUT, MemoryPcm(PCM))
    store = SavedAudioStore.create(plan_at(drive, tmp_path), tmp_path)
    saved = store.reading(ReadPass.COPY, 2)
    originals = tuple(packet(i + 1) for i in range(MAX_PREVIOUS_ATTEMPTS))
    previous = PreviousRead(
        TAIL,
        PCM[15 * 2352 : 16 * 2352],
        MAX_PREVIOUS_ATTEMPTS,
        originals,
        completed_read_count=MAX_PREVIOUS_ATTEMPTS,
    )
    saved.save(SectorAddress(15), previous.pcm, CancellationToken())
    saved.save_work(
        ReadWork(source=TAIL, attempts=MAX_PREVIOUS_ATTEMPTS), CancellationToken()
    )
    saved.save_previous_read(previous, CancellationToken())
    with drive.open(LAYOUT.media_id) as session:
        reader = SecureReader(session, drive.info, AVAILABLE, SETTINGS, saved=saved)
        with pytest.raises(SecureReadError):
            reader.read(SectorAddress(16), SectorCount(1), CancellationToken())
    assert reader.report.attempts == 1
    assert reader.report.requested_sectors == 3
    assert (
        saved.accepted(SectorAddress(15), SectorCount(1), CancellationToken()) is None
    )
    retained = saved.previous(TAIL, LAYOUT.media_id, CancellationToken())
    assert retained is not None
    assert retained.attempts == MAX_PREVIOUS_ATTEMPTS
    assert len(retained.observations) == MAX_PREVIOUS_ATTEMPTS


def test_invalidating_a_delivered_tail_removes_its_reconstructed_count() -> None:
    from openaudiocopy.core.extraction.secure.reader import _ReadStatistics
    from openaudiocopy.core.models.recovery import FragmentSource, ReconstructedSpan

    statistics = _ReadStatistics()
    prefix = SampleRange(SampleFramePosition(0), SampleFramePosition(588))
    tail = SampleRange(SampleFramePosition(588), SampleFramePosition(1176))
    future = SampleRange(SampleFramePosition(1176), SampleFramePosition(1764))
    for source in (prefix, tail, future):
        statistics.reconstructed_block(
            (ReconstructedSpan(source, (FragmentSource(1, 0, source.start * 2),)),)
        )
    statistics.delivered_block(SampleRange(prefix.start, tail.end), retained_tail=tail)
    statistics.discard_source(tail)

    assert statistics.reconstructed_frames == prefix.frames + future.frames
    assert all(span.source != tail for span in statistics.reconstructed)
    # Other unfinished children remain accountable, even beyond the report cap.
    statistics.reconstructed.clear()
    statistics.discard_source(future)
    assert statistics.reconstructed_frames == prefix.frames
