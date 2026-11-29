"""Database candidates respect frame-level acceptance and inherited placement."""

from dataclasses import replace
from pathlib import Path

import pytest
from core.test_secure_reader import AVAILABLE, LOW, PCM, drive
from recovery.test_saved_portions import _part, _range, _store

from openaudiocopy.application.recovery.candidates import CandidateReader
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import ReadBlock
from openaudiocopy.core.extraction.saved_audio import ReadWork, UnresolvedRead
from openaudiocopy.core.extraction.secure.confirmed import ConflictingAudio
from openaudiocopy.core.extraction.secure.reader import SecureReader
from openaudiocopy.core.models.units import SectorAddress, SectorCount


def test_saved_partial_frames_constrain_the_remaining_candidate(tmp_path: Path) -> None:
    _storage, saved = _store(tmp_path)
    cancel = CancellationToken()
    candidate = b"\x01\x02\x03\x04" * 588
    saved.save(SectorAddress(0), candidate, cancel, unresolved=(_range(0, 588),))
    portions = (_part(0, 3), _part(10, 15), _part(580, 588))
    saved.save_confirmed(portions, cancel)
    source = drive()
    with source.open(source.layout.media_id) as session:
        secure = SecureReader(session, source.info, AVAILABLE, LOW, saved=saved)
        reader = CandidateReader(secure, saved, align=False)
        result = reader.read(SectorAddress(0), SectorCount(1), cancel)

    expected = bytearray(candidate)
    for part in portions:
        expected[part.start * 4 : (part.start + part.frames) * 4] = part.pcm
    assert result.pcm == expected
    assert reader.uncertain == [_range(3, 10), _range(15, 580)]
    assert secure.report.attempts == 0
    assert not result.fresh and result.acquisition_id is None


def test_inherited_parent_suffix_cannot_confirm_the_candidate_child(
    tmp_path: Path,
) -> None:
    _storage, saved = _store(tmp_path)
    cancel = CancellationToken()
    shifted = PCM[2 : 3 * 2352] + PCM[3 * 2352 : 3 * 2352 + 2]
    observations = tuple(
        ReadBlock("disc", SectorAddress(0), shifted, index, True)
        for index in range(1, 7)
    )
    saved.save_work(ReadWork(source=_range(588, 1176), attempts=16), cancel)
    saved.failed(
        UnresolvedRead(
            source=_range(588, 1176),
            attempts=16,
            observations=observations,
            unresolved=(_range(588, 1176),),
            inherited_reads=6,
            recovering=True,
        ),
        cancel,
    )
    candidate = shifted[2352:4704]
    saved.save(SectorAddress(1), candidate, cancel, unresolved=(_range(588, 1176),))
    source = drive()
    with source.open(source.layout.media_id) as session:
        secure = SecureReader(session, source.info, AVAILABLE, LOW, saved=saved)
        reader = CandidateReader(secure, saved, align=False)
        result = reader.read(SectorAddress(1), SectorCount(1), cancel)

    assert result.pcm == candidate
    assert reader.uncertain == [_range(588, 1176)]
    assert secure.report.attempts == 0


def test_new_candidate_confirmation_cannot_override_accepted_audio(
    tmp_path: Path,
) -> None:
    store, saved = _store(tmp_path)
    cancel = CancellationToken()
    saved.save_confirmed((_part(100, 101, damaged=True),), cancel)
    saved.save_work(ReadWork(source=_range(0, 588), attempts=16), cancel)
    saved.failed(
        UnresolvedRead(
            source=_range(0, 588),
            attempts=16,
            observations=tuple(
                ReadBlock("disc", SectorAddress(0), PCM[:2352], index, True)
                for index in range(1, 7)
            ),
            unresolved=(_range(0, 588),),
            recovering=True,
        ),
        cancel,
    )
    saved.save(SectorAddress(0), PCM[:2352], cancel, unresolved=(_range(0, 588),))
    before = store.snapshot()
    source = drive()
    with source.open(source.layout.media_id) as session:
        secure = SecureReader(session, source.info, AVAILABLE, LOW, saved=saved)
        reader = CandidateReader(secure, saved, align=False)
        with pytest.raises(ConflictingAudio):
            reader.read(SectorAddress(0), SectorCount(1), cancel)

    assert store.snapshot().size == before.size
    assert store.snapshot().attempts == (
        replace(before.attempts[0], rejected_originals=6),
    )
    assert saved.accepted_portions(_range(0, 588), cancel) == ()
    assert secure.report.attempts == 0


def test_tied_candidate_sample_withdraws_its_earlier_partial_majority(
    tmp_path: Path,
) -> None:
    store, saved = _store(tmp_path)
    cancel = CancellationToken()
    saved.save_confirmed((_part(300, 301, damaged=True),), cancel)
    wrong = _part(300, 301, damaged=True).pcm
    observations = []
    for number in range(1, 33):
        pcm = bytearray(PCM[:2352])
        if number <= 9 or 17 <= number <= 23:
            pcm[1200:1204] = wrong
        observations.append(
            ReadBlock("disc", SectorAddress(0), bytes(pcm), number, True)
        )
    saved.save_work(ReadWork(source=_range(0, 588), attempts=32), cancel)
    saved.failed(
        UnresolvedRead(
            source=_range(0, 588),
            attempts=32,
            observations=tuple(observations),
            unresolved=(_range(300, 301),),
            recovering=True,
        ),
        cancel,
    )
    saved.save(SectorAddress(0), PCM[:2352], cancel, unresolved=(_range(0, 588),))

    source = drive()
    with source.open(source.layout.media_id) as session:
        secure = SecureReader(session, source.info, AVAILABLE, LOW, saved=saved)
        reader = CandidateReader(secure, saved, align=False)
        result = reader.read(SectorAddress(0), SectorCount(1), cancel)

    assert result.pcm == PCM[:2352]
    assert reader.uncertain == [_range(300, 301)]
    assert not saved.accepted_portions(_range(300, 301), cancel)
    assert store.snapshot().attempts[0].attempts == 32
    assert secure.report.attempts == 0
