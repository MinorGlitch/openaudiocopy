"""Coverage and retry markers remain coherent across interrupted publication."""

from pathlib import Path

import pytest
from recovery.test_saved_portions import PCM, _part, _range, _store

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import ReadBlock
from openaudiocopy.core.extraction.saved_audio import (
    ReadWork,
    SavedAudio,
    SavedReadStatus,
    UnresolvedRead,
)
from openaudiocopy.core.models.operation import ReadPass
from openaudiocopy.core.models.units import SectorAddress, SectorCount
from openaudiocopy.outputs.saved_audio import SavedAudioStore
from openaudiocopy.persistence.records import RecordCodec


@pytest.mark.parametrize("operation", ["extend", "replace", "complete", "invalidate"])
@pytest.mark.parametrize("interrupt", ["append", "published"])
def test_interrupted_update_exposes_one_complete_coverage_state(
    tmp_path: Path, operation: str, interrupt: str
) -> None:
    store, saved = _store(tmp_path)
    cancel = CancellationToken()
    source = _range(0, 588)
    originals = tuple(
        ReadBlock(
            "disc",
            SectorAddress(0),
            PCM[:2352],
            index + 1,
            True,
            bytes([index % 2]) * 588,
        )
        for index in range(8)
    )
    saved.save_confirmed((_part(0, 100), _part(1176, 1764)), cancel)
    other_pass = store.reading(ReadPass.TEST, 1)
    other_pass.save_confirmed((_part(0, 588),), cancel)
    saved.save_work(ReadWork(source=source, attempts=16), cancel)
    saved.failed(
        UnresolvedRead(
            source=source,
            attempts=16,
            observations=originals,
            unresolved=(_range(100, 588),),
            check_after_reads=8,
            rejected_rounds=2,
            inherited_reads=3,
            position_disputed=True,
            needs_following_context=True,
            recovering=True,
        ),
        cancel,
    )
    before = store.snapshot()
    publications = []

    def appending(_snapshot: SavedAudio, _size: int) -> None:
        if interrupt == "append":
            raise OSError("Interrupted append")

    def published() -> None:
        publications.append(store.snapshot())
        if interrupt == "published":
            raise OSError("Interrupted callback")

    store.appending = appending
    store.changed = published

    def update() -> None:
        if operation == "extend":
            saved.save_confirmed((_part(100, 200), _part(300, 400)), cancel)
        elif operation == "replace":
            saved.replace_confirmed(source, (_part(50, 150), _part(300, 400)), cancel)
        elif operation == "complete":
            saved.replace_complete(source, PCM[:2352], cancel)
        else:
            saved.invalidate_accepted(source, cancel)

    if interrupt == "append" and operation == "invalidate":
        update()
    else:
        with pytest.raises(OSError, match="Interrupted"):
            update()

    committed = interrupt == "published" or operation == "invalidate"
    assert len(publications) == int(committed)
    snapshot = store.snapshot()
    codec = RecordCodec(SavedAudio)
    resumed = SavedAudioStore(codec.decode(codec.encode(snapshot), SavedAudio))
    restored = resumed.reading(ReadPass.COPY, 1)
    expected = (_part(0, 100),)
    if committed:
        expected = {
            "extend": (_part(0, 200), _part(300, 400)),
            "replace": (_part(50, 150), _part(300, 400)),
            "complete": (_part(0, 588),),
            "invalidate": (),
        }[operation]
    else:
        assert snapshot == before

    assert restored.accepted_portions(source, cancel) == expected
    assert restored.accepted(SectorAddress(2), SectorCount(1), cancel) == PCM[4704:7056]
    assert (
        resumed.reading(ReadPass.TEST, 1).accepted(
            SectorAddress(0), SectorCount(1), cancel
        )
        == PCM[:2352]
    )
    pending = restored.previous(source, "disc", cancel)
    if committed and operation == "complete":
        assert pending is None
    else:
        assert pending is not None
        assert pending.observations == originals
        assert pending.attempts == 16
        assert pending.inherited_reads == 3
        assert pending.rejected_rounds == 2
        assert pending.position_disputed
        settled_check = committed and operation in ("replace", "invalidate")
        assert pending.check_after_reads == (None if settled_check else 8)
        assert pending.needs_following_context == (not settled_check)


@pytest.mark.parametrize("replacement", [False, True])
def test_second_portion_append_failure_keeps_old_coverage_and_due_check(
    tmp_path: Path,
    replacement: bool,
) -> None:
    store, saved = _store(tmp_path)
    cancel = CancellationToken()
    source = _range(0, 588)
    saved.save_confirmed((_part(0, 100),), cancel)
    saved.save_work(ReadWork(source=source, attempts=16), cancel)
    saved.failed(
        UnresolvedRead(source, 16, (), (source,), check_after_reads=0, recovering=True),
        cancel,
    )
    before = store.snapshot()
    calls = 0
    publications = []

    def appending(_snapshot: SavedAudio, _size: int) -> None:
        nonlocal calls
        calls += 1
        if calls == 2:
            raise OSError("Interrupted second append")

    store.appending = appending
    store.changed = lambda: publications.append(store.snapshot())
    with pytest.raises(OSError, match="second append"):
        if replacement:
            saved.replace_confirmed(source, (_part(50, 150), _part(300, 400)), cancel)
        else:
            saved.save_confirmed((_part(100, 200), _part(300, 400)), cancel)

    assert not publications
    assert store.snapshot().blocks == before.blocks
    assert store.snapshot().attempts == before.attempts
    assert saved.accepted_portions(source, cancel) == (_part(0, 100),)
    assert saved.pending_checks(source) == (source,)


def test_completion_by_multiple_portions_publishes_settled_state_once(
    tmp_path: Path,
) -> None:
    store, saved = _store(tmp_path)
    cancel = CancellationToken()
    source = _range(0, 588)
    saved.save(SectorAddress(0), PCM[:2352], cancel, unresolved=(source,))
    saved.save_confirmed((_part(100, 200),), cancel)
    saved.save_work(ReadWork(source=source, attempts=16), cancel)
    saved.failed(
        UnresolvedRead(source, 16, (), (source,), check_after_reads=0, recovering=True),
        cancel,
    )
    published = []

    def changed() -> None:
        published.append(store.snapshot())
        assert not saved.pending_checks(source)
        assert saved.previous(source, "disc", cancel) is None
        assert saved.accepted_portions(source, cancel) == (_part(0, 588),)
        raise OSError("Published callback stopped")

    store.changed = changed
    with pytest.raises(OSError, match="Published callback"):
        saved.save_confirmed((_part(0, 100), _part(200, 588)), cancel)

    assert len(published) == 1
    assert not store.snapshot().attempts
    assert all(
        block.status == SavedReadStatus.ACCEPTED for block in store.snapshot().blocks
    )
