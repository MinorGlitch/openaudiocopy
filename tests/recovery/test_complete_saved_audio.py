"""A complete checked range replaces pending partial PCM in one publication."""

from pathlib import Path

import pytest
from core.test_secure_reader import PCM
from recovery.test_saved_portions import _part, _range, _store

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.devices import ReadBlock
from openaudiocopy.core.extraction.samples import PcmBlock
from openaudiocopy.core.extraction.saved_audio import ReadWork, UnresolvedRead
from openaudiocopy.core.models.units import (
    SampleFramePosition,
    SampleRange,
    SectorAddress,
    SectorCount,
)
from openaudiocopy.outputs.saved_audio import SavedAudioStore, SavedTrackAudio


def prepared(tmp_path: Path) -> tuple[SavedAudioStore, SavedTrackAudio, SampleRange]:
    store, saved = _store(tmp_path)
    token = CancellationToken()
    damaged = bytearray(PCM[400 * 4 : 800 * 4])
    damaged[(600 - 400) * 4] ^= 1
    saved.save_confirmed(
        (
            PcmBlock(SampleFramePosition(400), bytes(damaged), observed=True),
            _part(900, 1400),
        ),
        token,
    )
    source = _range(588, 1176)
    saved.save_work(ReadWork(source=source, attempts=64), token)
    saved.failed(
        UnresolvedRead(
            source=source,
            attempts=64,
            observations=(ReadBlock("test", SectorAddress(0), PCM, 1, True),),
            unresolved=(source,),
            check_after_reads=1,
            recovering=True,
        ),
        token,
    )
    return store, saved, source


@pytest.mark.parametrize("interrupt", [False, True])
def test_complete_replacement_publishes_coverage_and_settles_range_atomically(
    tmp_path: Path, interrupt: bool
) -> None:
    store, saved, source = prepared(tmp_path)
    before = store.snapshot()
    old_file = before.path.read_bytes()
    publications = []

    def changed() -> None:
        publications.append(store.snapshot())
        if interrupt:
            raise JobCancelled()

    store.changed = changed
    if interrupt:
        with pytest.raises(JobCancelled):
            saved.replace_complete(source, PCM[2352:4704], CancellationToken())
    else:
        saved.replace_complete(source, PCM[2352:4704], CancellationToken())

    assert len(publications) == 1
    assert not publications[0].attempts
    assert (
        saved.accepted(SectorAddress(1), SectorCount(1), CancellationToken())
        == PCM[2352:4704]
    )
    assert saved.accepted_portions(_range(400, 588), CancellationToken()) == (
        _part(400, 588),
    )
    assert saved.accepted_portions(_range(1176, 1400), CancellationToken()) == (
        _part(1176, 1400),
    )
    assert before.path.read_bytes()[: len(old_file)] == old_file
    assert store.snapshot().size == before.size + 2352


def test_interruption_before_replacement_append_keeps_due_comparison(
    tmp_path: Path,
) -> None:
    store, saved, source = prepared(tmp_path)
    before = store.snapshot()
    old_file = before.path.read_bytes()

    def stop(*_args: object) -> None:
        raise JobCancelled()

    store.appending = stop
    with pytest.raises(JobCancelled):
        saved.replace_complete(source, PCM[2352:4704], CancellationToken())
    assert store.snapshot() == before
    assert before.path.read_bytes() == old_file
    assert before.attempts[0].check_after_reads == 1
    assert before.attempts[0].attempts == 64


def test_complete_replacement_requires_exact_pending_range(tmp_path: Path) -> None:
    store, saved, source = prepared(tmp_path)
    before = store.snapshot()
    for extent, pcm in ((_range(0, 588), PCM[:2352]), (source, PCM[:2351])):
        with pytest.raises(ValueError, match="pending whole range"):
            saved.replace_complete(extent, pcm, CancellationToken())
        assert store.snapshot() == before
