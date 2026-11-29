"""Later overlap rereads share the ordinary current-block quota and lifecycle."""

import random
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

import pytest

from openaudiocopy.application.recovery.candidates import CandidateReader
from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.devices import ReadBlock
from openaudiocopy.core.extraction.saved_audio import SavedAudio
from openaudiocopy.core.extraction.secure.reader import SecureReader, SecureReadError
from openaudiocopy.core.models.disc import DiscLayout, DiscTrack
from openaudiocopy.core.models.operation import ReadPass
from openaudiocopy.core.models.recovery import (
    ReadMode,
    ReadObservation,
    RecoveryProgress,
    RecoveryQuality,
    SecureSettings,
)
from openaudiocopy.core.models.units import (
    SampleFramePosition,
    SampleRange,
    SectorAddress,
    SectorCount,
)
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.devices.virtual import MemoryPcm, VirtualDrive
from openaudiocopy.outputs.saved_audio import SavedAudioStore, SavedTrackAudio
from openaudiocopy.persistence.records import RecordCodec

PCM = random.Random(85942).randbytes(20 * 2352)
LAYOUT = DiscLayout(
    "overlap-reconfirmation-review",
    (DiscTrack(1, SectorAddress(0), SectorAddress(20)),),
    SectorAddress(20),
)
PREVIOUS = SampleRange(SampleFramePosition(10 * 588), SampleFramePosition(11 * 588))
CURRENT = SampleRange(SampleFramePosition(11 * 588), SampleFramePosition(12 * 588))
AVAILABLE = SampleRange(SampleFramePosition(0), SampleFramePosition(20 * 588))
SETTINGS = SecureSettings(quality=RecoveryQuality.LOW, align_reads=False)


class Replies:
    def __init__(self, mode: str) -> None:
        self.layout = LAYOUT
        self.mode = mode
        self.requests = 0

    def read(
        self,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
        *,
        bypass_cache: bool = False,
        c2: bool = False,
    ) -> ReadBlock:
        self.requests += 1
        pcm = bytearray(PCM[start * 2352 : (start + count) * 2352])
        faults = []
        if self.mode != "clean":
            # The current block's first three packets agree on a wrong frame.
            # Its second packet also contradicts the already delivered tail.
            if 3 <= self.requests <= 5:
                faults.append(CURRENT.start + 100)
            if self.requests == 4:
                faults.append(PREVIOUS.start + 200)
            if self.mode == "tie" and 14 <= self.requests <= 18:
                faults.append(CURRENT.start + 100)
        for frame in faults:
            offset = (frame - start * 588) * 4
            if 0 <= offset < len(pcm):
                pcm[offset] ^= 0x27
        return ReadBlock(
            LAYOUT.media_id,
            start,
            bytes(pcm),
            acquisition_id=(
                5 if self.mode == "duplicate" and self.requests > 5 else self.requests
            ),
            fresh=not (self.mode == "cached" and self.requests > 5),
        )


class WrongPredecessor(Replies):
    def read(
        self,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
        *,
        bypass_cache: bool = False,
        c2: bool = False,
    ) -> ReadBlock:
        block = super().read(start, count, cancel, bypass_cache=bypass_cache, c2=c2)
        if self.requests <= 2:
            pcm = bytearray(block.pcm)
            offset = (PREVIOUS.start + 200 - start * 588) * 4
            assert 0 <= offset < len(pcm)
            pcm[offset] ^= 0x27
            return replace(block, pcm=bytes(pcm))
        return block


def created(
    tmp_path: Path,
    session: Replies,
    observe: Callable[[ReadObservation], None] | None = None,
    *,
    settings: SecureSettings = SETTINGS,
) -> tuple[SecureReader, SavedTrackAudio, SavedAudioStore, VirtualDrive]:
    drive = VirtualDrive(LAYOUT, MemoryPcm(PCM))
    plan = make_plan(
        drive.info,
        LAYOUT,
        [1],
        {},
        tmp_path,
        ExtractionSettings(
            read_mode=ReadMode.SECURE,
            secure=settings,
            use_accuraterip=False,
            use_ctdb=False,
        ),
    )
    store = SavedAudioStore.create(plan, tmp_path)
    saved = store.reading(ReadPass.COPY, 1)
    reader = SecureReader(
        session,
        drive.info,
        AVAILABLE,
        settings,
        saved=saved,
        observe=observe,
        block_sectors=SectorCount(1),
    )
    return reader, saved, store, drive


def prepared(
    tmp_path: Path,
    session: Replies,
    observe: Callable[[ReadObservation], None] | None = None,
    *,
    first_is_correct: bool = True,
) -> tuple[SecureReader, SavedTrackAudio, SavedAudioStore, VirtualDrive]:
    reader, saved, store, drive = created(tmp_path, session, observe)
    first = reader.read(SectorAddress(10), SectorCount(1), CancellationToken())
    assert (first.pcm == PCM[10 * 2352 : 11 * 2352]) is first_is_correct
    assert session.requests == 2
    return reader, saved, store, drive


@pytest.mark.parametrize(
    "mode,observations", (("cached", 3), ("duplicate", 3), ("tie", 16))
)
def test_current_block_keeps_its_budget_and_unknown_originals(
    tmp_path: Path, mode: str, observations: int
) -> None:
    session = Replies(mode)
    reader, saved, _, _ = prepared(tmp_path, session)
    with pytest.raises(SecureReadError):
        reader.read(SectorAddress(11), SectorCount(1), CancellationToken())

    assert (
        session.requests == reader.report.attempts == 2 + RecoveryQuality.LOW.attempts
    )
    current = saved.previous(CURRENT, LAYOUT.media_id, CancellationToken())
    assert current is not None
    assert current.attempts == RecoveryQuality.LOW.attempts
    assert len(current.observations) == observations
    assert (
        saved.accepted(SectorAddress(11), SectorCount(1), CancellationToken()) is None
    )


@pytest.mark.parametrize("cancel_after", (3, 4, 8, 15, 16))
def test_cancelled_shared_loop_preserves_both_histories_through_json(
    tmp_path: Path, cancel_after: int
) -> None:
    token = CancellationToken()

    def cancelled(observation: ReadObservation) -> None:
        if observation.source == CURRENT and observation.attempt == cancel_after:
            token.cancel()
            token.check()

    session = Replies("varying")
    reader, _, store, drive = prepared(tmp_path, session, cancelled)
    with pytest.raises(JobCancelled):
        reader.read(SectorAddress(11), SectorCount(1), token)
    assert session.requests == 2 + cancel_after
    codec = RecordCodec(SavedAudio)
    snapshot = codec.decode(codec.encode(store.snapshot()), SavedAudio)
    assert snapshot.previous_read is not None
    assert snapshot.previous_read.completed_read_count in (2, 16)
    saved = SavedAudioStore(snapshot).reading(ReadPass.COPY, 1)
    current = saved.previous(CURRENT, LAYOUT.media_id, CancellationToken())
    if cancel_after < 16:
        assert current is not None
        assert current.attempts == cancel_after
        assert len(current.observations) == cancel_after
        original_pcm = tuple(block.pcm for block in current.observations)
    else:
        original_pcm = ()

    fresh = Replies("clean")
    resumed = SecureReader(
        fresh,
        drive.info,
        AVAILABLE,
        SETTINGS,
        saved=saved,
        block_sectors=SectorCount(1),
    )
    try:
        resumed.check_saved_audio(CURRENT, CancellationToken())
    except SecureReadError:
        # An uncertain saved predecessor is invalidated without any hidden I/O.
        assert fresh.requests == 0
        resumed = SecureReader(
            fresh,
            drive.info,
            AVAILABLE,
            SETTINGS,
            saved=saved,
            block_sectors=SectorCount(1),
        )
    assert fresh.requests == 0
    if original_pcm:
        restored = saved.previous(CURRENT, LAYOUT.media_id, CancellationToken())
        assert restored is not None
        assert tuple(block.pcm for block in restored.observations) == original_pcm
    prior = saved.previous(PREVIOUS, LAYOUT.media_id, CancellationToken())
    allowance = (16 - cancel_after) + (16 - prior.attempts if prior else 0)

    first = resumed.read(SectorAddress(10), SectorCount(1), CancellationToken())
    second = resumed.read(SectorAddress(11), SectorCount(1), CancellationToken())
    assert first.pcm + second.pcm == PCM[10 * 2352 : 12 * 2352]
    assert fresh.requests <= allowance


def test_current_publication_already_has_later_predecessor_originals(
    tmp_path: Path,
) -> None:
    session = WrongPredecessor("clean")
    reader, _, store, drive = prepared(tmp_path, session, first_is_correct=False)
    publications: list[SavedAudio] = []
    codec = RecordCodec(SavedAudio)

    def interrupted_publication() -> None:
        state = store.snapshot()
        if publications or not any(
            item.source == CURRENT and item.attempts == 16 for item in state.attempts
        ):
            return
        # Reopen exactly the published bytes, independent of later cleanup writes.
        path = tmp_path / "published.pcm"
        path.write_bytes(state.path.read_bytes()[: state.size])
        stat = path.stat()
        state = replace(state, path=path, device=stat.st_dev, inode=stat.st_ino)
        publications.append(codec.decode(codec.encode(state), SavedAudio))
        raise OSError("Stopped current publication")

    store.changed = interrupted_publication
    with pytest.raises(OSError, match="Stopped current publication"):
        reader.read(SectorAddress(11), SectorCount(1), CancellationToken())
    assert len(publications) == 1
    saved = SavedAudioStore(publications[0]).reading(ReadPass.COPY, 1)
    # The current history is published after invalidating the contrary
    # predecessor. Overlap observations belong to the current owner's work;
    # retaining them does not also spend the predecessor's acquisition allowance.
    previous = saved.previous(PREVIOUS, LAYOUT.media_id, CancellationToken())
    assert previous is not None and previous.attempts == 12
    assert len(previous.observations) == 12
    assert (
        saved.accepted(SectorAddress(10), SectorCount(1), CancellationToken()) is None
    )
    fresh = Replies("clean")
    resumed = SecureReader(
        fresh,
        drive.info,
        AVAILABLE,
        SETTINGS,
        saved=saved,
        block_sectors=SectorCount(1),
    )
    resumed.check_saved_audio(PREVIOUS, CancellationToken())
    assert fresh.requests == 0
    before = {record.source: record.attempts for record in saved.read_work()}
    assert before == {PREVIOUS: 2, CURRENT: 16}
    result = resumed.read(SectorAddress(10), SectorCount(2), CancellationToken())
    assert result.pcm == PCM[10 * 2352 : 12 * 2352]
    assert 0 < fresh.requests <= RecoveryQuality.LOW.attempts - before[PREVIOUS]
    after = {record.source: record.attempts for record in saved.read_work()}
    assert after[CURRENT] == before[CURRENT]
    assert after[PREVIOUS] - before[PREVIOUS] == fresh.requests
    assert (
        saved.accepted(SectorAddress(10), SectorCount(1), CancellationToken())
        == PCM[10 * 2352 : 11 * 2352]
    )


def test_initial_accepted_publication_keeps_its_completion_originals(
    tmp_path: Path,
) -> None:
    reader, _, store, drive = created(tmp_path, WrongPredecessor("clean"))
    publications: list[SavedAudio] = []
    codec = RecordCodec(SavedAudio)

    def interrupted_publication() -> None:
        state = store.snapshot()
        if publications or not any(item.source == PREVIOUS for item in state.blocks):
            return
        path = tmp_path / "first-publication.pcm"
        path.write_bytes(state.path.read_bytes()[: state.size])
        stat = path.stat()
        state = replace(state, path=path, device=stat.st_dev, inode=stat.st_ino)
        publications.append(codec.decode(codec.encode(state), SavedAudio))
        raise OSError("Stopped first publication")

    store.changed = interrupted_publication
    with pytest.raises(OSError, match="Stopped first publication"):
        reader.read(SectorAddress(10), SectorCount(1), CancellationToken())
    assert len(publications) == 1
    saved = SavedAudioStore(publications[0]).reading(ReadPass.COPY, 1)
    fresh = Replies("clean")
    resumed = SecureReader(
        fresh,
        drive.info,
        AVAILABLE,
        SETTINGS,
        saved=saved,
        block_sectors=SectorCount(1),
    )
    # Reusing the first sector must preserve its two original observations;
    # later clean overlap then rejects it within the ordinary second-block budget.
    with pytest.raises(SecureReadError):
        resumed.read(SectorAddress(10), SectorCount(2), CancellationToken())
    assert fresh.requests <= RecoveryQuality.LOW.attempts
    assert (
        saved.accepted(SectorAddress(10), SectorCount(1), CancellationToken()) is None
    )


@pytest.mark.parametrize(
    "candidate,single_read", ((False, False), (True, False), (True, True))
)
def test_confirmed_child_reuse_keeps_originals_for_later_overlap(
    tmp_path: Path,
    candidate: bool,
    single_read: bool,
) -> None:
    class ParentReplies(Replies):
        def read(
            self,
            start: SectorAddress,
            count: SectorCount,
            cancel: CancellationToken,
            *,
            bypass_cache: bool = False,
            c2: bool = False,
        ) -> ReadBlock:
            block = super().read(start, count, cancel, bypass_cache=bypass_cache, c2=c2)
            pcm = bytearray(block.pcm)
            first = (10 * 588 + 100 - start * 588) * 4
            pcm[first : first + 4] = self.requests.to_bytes(4, "little")
            pcm[(14 * 588 + 100 - start * 588) * 4] ^= 0x27
            if self.requests == 1:
                left = ((10 - start) * 1176 + 400) * 2
                right = ((10 - start) * 1176 + 600) * 2
                pcm = pcm[:left] + pcm[left + 2 : right] + pcm[right - 2 :]
            return replace(block, pcm=bytes(pcm))

    class LaterReplies(Replies):
        def read(
            self,
            start: SectorAddress,
            count: SectorCount,
            cancel: CancellationToken,
            *,
            bypass_cache: bool = False,
            c2: bool = False,
        ) -> ReadBlock:
            block = super().read(start, count, cancel, bypass_cache=bypass_cache, c2=c2)
            if self.requests <= 16 and self.requests % 2:
                pcm = bytearray(block.pcm)
                pcm[(15 * 588 + 100 - start * 588) * 4] ^= 0x55
                return replace(block, pcm=bytes(pcm))
            return block

    settings = replace(SETTINGS, quality=RecoveryQuality.HIGH)
    session = ParentReplies("clean")
    _, saved, store, drive = created(tmp_path, session, settings=settings)
    token = CancellationToken()

    def cancel_parent(progress: RecoveryProgress) -> None:
        if progress.attempt == 16:
            token.cancel()
            token.check()

    reader = SecureReader(
        session,
        drive.info,
        AVAILABLE,
        settings,
        saved=saved,
        progress=cancel_parent,
    )
    with pytest.raises(JobCancelled):
        reader.read(SectorAddress(10), SectorCount(5), token)
    codec = RecordCodec(SavedAudio)
    snapshot = codec.decode(codec.encode(store.snapshot()), SavedAudio)
    saved = SavedAudioStore(snapshot).reading(ReadPass.COPY, 1)
    fresh = LaterReplies("clean")
    resumed = SecureReader(
        fresh,
        drive.info,
        AVAILABLE,
        settings,
        saved=saved,
        block_sectors=SectorCount(1),
    )
    selected = CandidateReader(resumed, saved, align=False) if candidate else resumed
    if single_read:
        # The candidate has already appended the future child's PCM when a
        # later current-block acquisition invalidates it. It must discard the
        # combined result, not swallow that refusal at the current cursor.
        with pytest.raises(SecureReadError):
            selected.read(SectorAddress(12), SectorCount(4), CancellationToken())
        # The first completed recovery round already establishes a competing
        # position for the preceding sector. Invalidate it immediately.
        assert fresh.requests == 16
        assert (
            saved.accepted(SectorAddress(14), SectorCount(1), CancellationToken())
            is None
        )
        return

    reused = selected.read(SectorAddress(12), SectorCount(3), CancellationToken())
    assert reused.pcm != PCM[12 * 2352 : 15 * 2352]
    assert fresh.requests == 0

    # Sixteen originals proved the future child at the parent check. The next
    # block supplies over sixteen contrary intact overlaps before completing.
    # Their contradiction must remain observable after saved-child reuse.
    with pytest.raises(SecureReadError):
        resumed.read(SectorAddress(15), SectorCount(1), CancellationToken())
    assert fresh.requests <= RecoveryQuality.HIGH.attempts
    assert (
        saved.accepted(SectorAddress(14), SectorCount(1), CancellationToken()) is None
    )
