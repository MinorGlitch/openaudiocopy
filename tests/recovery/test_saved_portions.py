"""Frame-level accepted audio remains distinct from raw retry observations."""

from dataclasses import replace
from pathlib import Path

import pytest
from core.test_secure_reader import PCM, drive

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.devices import ReadBlock
from openaudiocopy.core.extraction.samples import PcmBlock
from openaudiocopy.core.extraction.saved_audio import (
    ReadWork,
    SavedAudio,
    SavedReadStatus,
    UnresolvedRead,
)
from openaudiocopy.core.models.operation import ReadPass
from openaudiocopy.core.models.units import (
    SampleFramePosition,
    SampleRange,
    SectorAddress,
    SectorCount,
)
from openaudiocopy.core.planning.plan import make_plan
from openaudiocopy.outputs.saved_audio import SavedAudioStore, SavedTrackAudio
from openaudiocopy.persistence.records import RecordCodec


def _range(first: int, end: int) -> SampleRange:
    return SampleRange(SampleFramePosition(first), SampleFramePosition(end))


def _part(first: int, end: int, *, damaged: bool = False) -> PcmBlock:
    pcm = PCM[first * 4 : end * 4]
    if damaged:
        pcm = bytes([pcm[0] ^ 1]) + pcm[1:]
    return PcmBlock(SampleFramePosition(first), pcm, observed=True)


def _store(tmp_path: Path) -> tuple[SavedAudioStore, SavedTrackAudio]:
    source = drive()
    plan = make_plan(source.info, source.layout, [1], {}, tmp_path)
    store = SavedAudioStore.create(plan, tmp_path)
    return store, store.reading(ReadPass.COPY, 1)


def test_partial_frames_are_absolute_clipped_and_scoped(tmp_path: Path) -> None:
    store, saved = _store(tmp_path)
    cancel = CancellationToken()
    saved.save_confirmed((_part(12, 17), _part(3, 8)), cancel)

    assert saved.accepted_portions(_range(5, 15), cancel) == (
        _part(5, 8),
        _part(12, 15),
    )
    assert saved.accepted(SectorAddress(0), SectorCount(1), cancel) is None
    assert saved.accepted_portions(_range(8, 12), cancel) == ()
    assert (
        store.reading(ReadPass.TEST, 1).accepted_portions(_range(0, 20), cancel) == ()
    )
    assert (
        store.reading(ReadPass.COPY, 2).accepted_portions(_range(0, 20), cancel) == ()
    )
    assert store.snapshot().size == 10 * 4


def test_overlapping_batches_append_each_accepted_frame_once(tmp_path: Path) -> None:
    store, saved = _store(tmp_path)
    cancel = CancellationToken()
    saved.save_confirmed((_part(5, 10), _part(0, 7), _part(10, 12)), cancel)
    assert store.snapshot().size == 12 * 4
    saved.save_confirmed((_part(8, 16), _part(18, 20), _part(14, 19)), cancel)
    assert store.snapshot().size == 20 * 4
    saved.save_confirmed((_part(2, 17),), cancel)
    assert store.snapshot().size == 20 * 4
    assert saved.accepted_portions(_range(0, 20), cancel) == (_part(0, 20),)

    saved.save(SectorAddress(0), PCM[:2352], cancel)
    assert store.snapshot().size == 2352
    assert saved.accepted(SectorAddress(0), SectorCount(1), cancel) == PCM[:2352]
    saved.save(SectorAddress(0), PCM[:2352], cancel)
    assert store.snapshot().size == 2352


@pytest.mark.parametrize("within_batch", (False, True))
def test_late_conflict_is_rejected_before_any_save(
    tmp_path: Path, within_batch: bool
) -> None:
    store, saved = _store(tmp_path)
    cancel = CancellationToken()
    saved.save_confirmed((_part(100, 110),), cancel)
    before = store.snapshot()
    before_pcm = before.path.read_bytes()
    notifications = []
    store.changed = lambda: notifications.append(store.snapshot())
    portions = (_part(0, 10), _part(100, 110, damaged=True))
    if within_batch:
        portions = (_part(0, 10), _part(15, 20), _part(15, 18, damaged=True))

    with pytest.raises(ValueError, match="accepted audio|portions disagree"):
        saved.save_confirmed(portions, cancel)

    assert store.snapshot() == before
    assert before.path.read_bytes() == before_pcm
    assert notifications == []


def test_full_save_cannot_disagree_with_a_partial_accepted_frame(
    tmp_path: Path,
) -> None:
    store, saved = _store(tmp_path)
    cancel = CancellationToken()
    saved.save_confirmed((_part(100, 101),), cancel)
    before = store.snapshot()
    changed = bytearray(PCM[:2352])
    changed[400] ^= 1

    with pytest.raises(ValueError, match="Cannot replace accepted audio"):
        saved.save(SectorAddress(0), bytes(changed), cancel)

    assert store.snapshot() == before
    assert before.path.read_bytes() == PCM[400:404]


def test_acceptance_discards_a_fully_covered_candidate_index(tmp_path: Path) -> None:
    store, saved = _store(tmp_path)
    cancel = CancellationToken()
    saved.save(SectorAddress(0), bytes(2352), cancel, unresolved=(_range(0, 588),))
    saved.save_confirmed((_part(0, 10),), cancel)
    assert saved.accepted(SectorAddress(0), SectorCount(1), cancel) is None
    assert saved.read(
        SectorAddress(0), SectorCount(1), cancel, candidates=True
    ) == bytes(2352)

    saved.save_confirmed((_part(10, 588),), cancel)
    assert all(b.status == SavedReadStatus.ACCEPTED for b in store.snapshot().blocks)
    assert saved.accepted(SectorAddress(0), SectorCount(1), cancel) == PCM[:2352]
    assert store.snapshot().size == 2 * 2352


def test_exact_candidate_does_not_hide_accepted_partial_coverage(
    tmp_path: Path,
) -> None:
    _storage, saved = _store(tmp_path)
    cancel = CancellationToken()
    saved.save_confirmed((_part(0, 200),), cancel)
    saved.save_confirmed((_part(200, 588),), cancel)
    # Old snapshots and later candidate retention may contain both forms.
    saved.save(SectorAddress(0), bytes(2352), cancel, unresolved=(_range(0, 588),))

    assert saved.accepted(SectorAddress(0), SectorCount(1), cancel) == PCM[:2352]
    assert saved.read(
        SectorAddress(0), SectorCount(1), cancel, candidates=True
    ) == bytes(2352)


def test_partial_save_preserves_quota_and_original_packets_across_json_restart(
    tmp_path: Path,
) -> None:
    store, saved = _store(tmp_path)
    cancel = CancellationToken()
    observations = tuple(
        ReadBlock("disc", SectorAddress(0), PCM[:2352], number, True)
        for number in range(1, 7)
    )
    pending = UnresolvedRead(
        source=_range(0, 588),
        attempts=17,
        observations=observations,
        unresolved=(_range(7, 8),),
        assessed=False,
        check_after_reads=12,
        rejected_rounds=1,
        inherited_reads=3,
        recovering=True,
    )
    saved.save_work(ReadWork(source=pending.source, attempts=pending.attempts), cancel)
    saved.failed(pending, cancel)
    original_records = store.snapshot().attempts[0]
    saved.save_confirmed((_part(0, 7), _part(8, 588)), cancel)
    assert store.snapshot().attempts == (original_records,)

    codec = RecordCodec(SavedAudio)
    snapshot = codec.decode(codec.encode(store.snapshot()), SavedAudio)
    restored = SavedAudioStore(snapshot).reading(ReadPass.COPY, 1)
    assert restored.accepted_portions(_range(0, 588), cancel) == (
        _part(0, 7),
        _part(8, 588),
    )
    assert restored.previous(_range(0, 588), "disc", cancel) == pending
    restored.save_confirmed((_part(7, 8),), cancel)
    assert restored.store.snapshot().attempts == ()
    assert restored.accepted(SectorAddress(0), SectorCount(1), cancel) == PCM[:2352]
    assert restored.store.snapshot().size == 7 * 2352


def test_full_save_settles_pending_attempt_even_without_appending_bytes(
    tmp_path: Path,
) -> None:
    store, saved = _store(tmp_path)
    cancel = CancellationToken()
    saved.save_confirmed((_part(0, 588),), cancel)
    saved.save_work(ReadWork(source=_range(0, 588), attempts=16), cancel)
    saved.failed(
        UnresolvedRead(_range(0, 588), 16, (), (_range(0, 588),), recovering=True),
        cancel,
    )
    before = store.snapshot().size
    saved.save(SectorAddress(0), PCM[:2352], cancel)

    assert store.snapshot().size == before
    assert store.snapshot().attempts == ()


@pytest.mark.parametrize("invalid", (b"", b"abc", b"abcde"))
def test_invalid_last_portion_cannot_commit_earlier_portions(
    tmp_path: Path, invalid: bytes
) -> None:
    store, saved = _store(tmp_path)
    before = store.snapshot()
    with pytest.raises(ValueError, match="complete observed frames"):
        saved.save_confirmed(
            (_part(0, 10), PcmBlock(SampleFramePosition(20), invalid, observed=True)),
            CancellationToken(),
        )
    assert store.snapshot() == before
    assert before.path.read_bytes() == b""


def test_cancelled_partial_save_has_no_effect(tmp_path: Path) -> None:
    store, saved = _store(tmp_path)
    before = store.snapshot()
    cancel = CancellationToken()
    cancel.cancel()
    with pytest.raises(JobCancelled):
        saved.save_confirmed((_part(0, 10), _part(15, 20)), cancel)
    assert store.snapshot() == before
    assert before.path.read_bytes() == b""


def test_interrupted_multi_portion_publication_is_complete_and_not_duplicated(
    tmp_path: Path,
) -> None:
    store, saved = _store(tmp_path)
    cancel = CancellationToken()

    class Interrupted(Exception):
        pass

    def stop_after_commit() -> None:
        raise Interrupted

    store.changed = stop_after_commit
    portions = (_part(0, 10), _part(15, 20))
    with pytest.raises(Interrupted):
        saved.save_confirmed(portions, cancel)

    snapshot = store.snapshot()
    assert snapshot.size == 15 * 4
    assert saved.accepted_portions(_range(0, 20), cancel) == portions
    codec = RecordCodec(SavedAudio)
    reopened = SavedAudioStore(codec.decode(codec.encode(snapshot), SavedAudio))
    resumed = reopened.reading(ReadPass.COPY, 1)
    resumed.save_confirmed(portions, cancel)
    assert resumed.accepted_portions(_range(0, 20), cancel) == portions
    assert reopened.snapshot().size == 15 * 4


def test_unobserved_padding_cannot_be_saved_as_confirmed(tmp_path: Path) -> None:
    store, saved = _store(tmp_path)
    before = store.snapshot()
    with pytest.raises(ValueError, match="complete observed frames"):
        saved.save_confirmed(
            (PcmBlock(SampleFramePosition(0), bytes(4), observed=False),),
            CancellationToken(),
        )
    assert store.snapshot() == before


def test_invalidation_preserves_outside_slices_candidates_and_retry_history(
    tmp_path: Path,
) -> None:
    store, saved = _store(tmp_path)
    cancel = CancellationToken()
    saved.save_confirmed((_part(0, 1176),), cancel)
    store.reading(ReadPass.TEST, 1).save_confirmed((_part(0, 1176),), cancel)
    saved.save(
        SectorAddress(0), PCM[: 3 * 2352], cancel, unresolved=(_range(1176, 1764),)
    )
    saved.save_work(ReadWork(source=_range(0, 1176), attempts=32), cancel)
    saved.failed(
        UnresolvedRead(
            source=_range(0, 1176),
            attempts=32,
            observations=(ReadBlock("disc", SectorAddress(0), PCM[:4704], 1, True),),
            unresolved=(_range(200, 800),),
            inherited_reads=1,
            recovering=True,
        ),
        cancel,
    )
    before = store.snapshot()
    contents = before.path.read_bytes()
    callbacks = []
    store.changed = lambda: callbacks.append(store.snapshot())
    saved.invalidate_accepted(_range(200, 800), cancel)

    assert len(callbacks) == 1
    assert store.snapshot().attempts == before.attempts
    assert store.snapshot().size == before.size
    assert before.path.read_bytes() == contents
    assert saved.accepted_portions(_range(0, 1176), cancel) == (
        _part(0, 200),
        _part(800, 1176),
    )
    assert store.reading(ReadPass.TEST, 1).accepted_portions(
        _range(0, 1176), cancel
    ) == (_part(0, 1176),)
    assert [b for b in store.snapshot().blocks if b.status == SavedReadStatus.CANDIDATE]
    retained = next(
        b
        for b in store.snapshot().blocks
        if b.kind == ReadPass.COPY and b.source.start == 800
    )
    original = next(b for b in before.blocks if b.kind == ReadPass.COPY)
    assert retained.offset == original.offset + 800 * 4

    codec = RecordCodec(SavedAudio)
    reopened = SavedAudioStore(codec.decode(codec.encode(store.snapshot()), SavedAudio))
    restored = reopened.reading(ReadPass.COPY, 1)
    assert restored.accepted(SectorAddress(0), SectorCount(2), cancel) is None
    assert restored.accepted_portions(_range(200, 800), cancel) == ()
    assert restored.accepted_portions(_range(800, 1176), cancel) == (_part(800, 1176),)
    restored.invalidate_accepted(_range(200, 800), cancel)
    assert reopened.snapshot() == store.snapshot()


def test_invalidation_validates_all_affected_pcm_before_index_changes(
    tmp_path: Path,
) -> None:
    store, saved = _store(tmp_path)
    cancel = CancellationToken()
    saved.save_confirmed((_part(0, 10), _part(20, 30)), cancel)
    before = store.snapshot()
    contents = bytearray(before.path.read_bytes())
    contents[-1] ^= 1
    before.path.write_bytes(contents)
    with pytest.raises(ValueError, match="has changed"):
        saved.invalidate_accepted(_range(5, 25), cancel)
    assert store.snapshot() == before


@pytest.mark.parametrize("interrupt", [False, True])
def test_invalidation_publishes_completed_check_with_removed_audio(
    tmp_path: Path, interrupt: bool
) -> None:
    store, saved = _store(tmp_path)
    cancel = CancellationToken()
    source = _range(0, 588)
    saved.save_confirmed((_part(100, 101), _part(600, 601)), cancel)
    observations = tuple(
        ReadBlock("disc", SectorAddress(0), PCM[:2352], number, True)
        for number in range(1, 33)
    )
    pending = UnresolvedRead(
        source=source,
        attempts=32,
        observations=observations,
        unresolved=(source,),
        check_after_reads=32,
        rejected_rounds=1,
        inherited_reads=16,
        recovering=True,
    )
    saved.save_work(ReadWork(source=_range(0, 1176), attempts=32), cancel)
    saved.failed(pending, cancel)
    sibling = replace(
        pending, source=_range(588, 1176), unresolved=(_range(588, 1176),)
    )
    saved.failed(sibling, cancel)
    other_pass = store.reading(ReadPass.TEST, 1)
    other_pass.save_work(
        ReadWork(source=pending.source, attempts=pending.attempts), cancel
    )
    other_pass.failed(pending, cancel)
    before = store.snapshot()
    publications = []

    def publish() -> None:
        publications.append(store.snapshot())
        if interrupt:
            raise OSError("Interrupted after publication")

    store.changed = publish
    if interrupt:
        with pytest.raises(OSError, match="Interrupted after publication"):
            saved.invalidate_accepted(source, cancel)
    else:
        saved.invalidate_accepted(source, cancel)

    assert len(publications) == 1
    snapshot = publications[0]
    assert snapshot.size == before.size
    expected = tuple(
        replace(attempt, check_after_reads=None, rejected_originals=32)
        if attempt.kind == ReadPass.COPY and attempt.source == source
        else attempt
        for attempt in before.attempts
    )
    assert snapshot.attempts == expected
    codec = RecordCodec(SavedAudio)
    reopened = SavedAudioStore(codec.decode(codec.encode(snapshot), SavedAudio))
    restored = reopened.reading(ReadPass.COPY, 1)
    assert restored.accepted_portions(source, cancel) == ()
    assert restored.accepted_portions(_range(588, 1176), cancel) == (_part(600, 601),)
    assert restored.previous(source, "disc", cancel) == replace(
        pending, check_after_reads=None, rejected_originals=32
    )
    assert restored.previous(sibling.source, "disc", cancel) == sibling
    assert (
        reopened.reading(ReadPass.TEST, 1).previous(source, "disc", cancel) == pending
    )


def test_sparse_save_does_not_load_unrelated_accepted_audio(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store, saved = _store(tmp_path)
    cancel = CancellationToken()
    saved.save_confirmed((_part(0, 10), _part(100, 110), _part(200, 210)), cancel)
    middle = next(b for b in store.snapshot().blocks if b.source.start == 100)
    from openaudiocopy.outputs import saved_audio

    original = saved_audio._read

    def read(audio: SavedAudio, block: saved_audio.SavedReadBlock) -> bytes:
        assert block != middle
        return original(audio, block)

    monkeypatch.setattr(saved_audio, "_read", read)
    saved.save_confirmed((_part(5, 15), _part(205, 215)), cancel)
    assert store.snapshot().size == 40 * 4
