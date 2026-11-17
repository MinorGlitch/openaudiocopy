"""Candidate publication retains conflicts found outside the requested suffix."""

from pathlib import Path

import pytest
from core.test_secure_reader import AVAILABLE, LOW, PCM, drive
from recovery.test_saved_portions import _part, _range, _store

from openaudiocopy.application.recovery.candidates import CandidateReader
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import ReadBlock
from openaudiocopy.core.extraction.conflicts import ReadConflicts
from openaudiocopy.core.extraction.samples import PcmBlock
from openaudiocopy.core.extraction.saved_audio import ReadWork, UnresolvedRead
from openaudiocopy.core.extraction.secure.reader import SecureReader
from openaudiocopy.core.models.units import (
    SampleFramePosition,
    SectorAddress,
    SectorCount,
)


@pytest.mark.parametrize("reuse_prefix", [False, True])
def test_conflict_is_checkpointed_before_candidate_publication(
    tmp_path: Path,
    reuse_prefix: bool,
) -> None:
    store, saved = _store(tmp_path)
    cancel = CancellationToken()
    saved.save(SectorAddress(0), PCM[:2352], cancel, unresolved=(_range(0, 588),))
    confirmed = [_part(500, 501)]
    if reuse_prefix:
        prefix = bytearray(PCM[: 400 * 4])
        prefix[100 * 4] ^= 1
        confirmed.append(PcmBlock(SampleFramePosition(0), bytes(prefix), True))
    saved.save_confirmed(tuple(confirmed), cancel)

    observations = []
    for index in range(16):
        pcm = bytearray(PCM[:2352])
        if index < 9:
            pcm[100 * 4] ^= 1
        if index < 8:
            pcm[500 * 4] ^= 1
        observations.append(
            ReadBlock("disc", SectorAddress(0), bytes(pcm), index + 1, True)
        )
    saved.save_work(ReadWork(source=_range(0, 588), attempts=16), cancel)
    saved.failed(
        UnresolvedRead(
            source=_range(0, 588),
            attempts=16,
            observations=tuple(observations),
            unresolved=(_range(500, 501),),
            assessed=True,
            recovering=True,
        ),
        cancel,
    )
    history = ReadConflicts()
    checkpointed = []

    def checkpoint() -> None:
        checkpointed.append(tuple(history.ranges))

    def interrupt_publication() -> None:
        assert checkpointed
        assert _range(100, 101) in checkpointed[-1]
        raise OSError("Interrupted candidate publication")

    store.changed = interrupt_publication
    source = drive()
    with source.open(source.layout.media_id) as session:
        reader = CandidateReader(
            SecureReader(session, source.info, AVAILABLE, LOW, saved=saved),
            saved,
            align=False,
            conflicts=history,
            checkpoint_conflicts=checkpoint,
        )
        with pytest.raises(OSError, match="Interrupted candidate publication"):
            reader.read(SectorAddress(0), SectorCount(1), cancel)

    assert _range(100, 101) in history.ranges
