"""An exhausted history can be reassessed without resetting its read budget."""

from dataclasses import replace
from pathlib import Path

import pytest
from core.test_secure_reader import AVAILABLE, LOW, PCM, drive

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import ReadBlock
from openaudiocopy.core.extraction.saved_audio import ReadWork, UnresolvedRead
from openaudiocopy.core.extraction.secure.reader import SecureReader
from openaudiocopy.core.models.disc import DiscLayout
from openaudiocopy.core.models.operation import ReadPass
from openaudiocopy.core.models.recovery import RecoveryQuality
from openaudiocopy.core.models.units import (
    SampleFramePosition,
    SampleRange,
    SectorAddress,
    SectorCount,
)
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.outputs.saved_audio import SavedAudioStore


class NoReadSession:
    def __init__(self, layout: DiscLayout) -> None:
        self.layout = layout

    def read(
        self,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
        *,
        bypass_cache: bool = False,
        c2: bool = False,
    ) -> ReadBlock:
        raise AssertionError("Reassessment must not issue another drive read")


@pytest.mark.parametrize("quality", tuple(RecoveryQuality))
def test_exhausted_assessed_history_can_recover_without_new_reads(
    tmp_path: Path, quality: RecoveryQuality
) -> None:
    source = drive()
    settings = replace(LOW, quality=quality)
    plan = make_plan(
        source.info,
        source.layout,
        [1],
        {},
        tmp_path,
        ExtractionSettings(secure=settings),
    )
    store = SavedAudioStore.create(plan, tmp_path)
    saved = store.reading(ReadPass.TEST, 1)
    wanted = SampleRange(SampleFramePosition(0), SampleFramePosition(588))
    originals = tuple(
        ReadBlock(source.layout.media_id, SectorAddress(0), PCM, index + 1, True)
        for index in range(quality.attempts)
    )
    saved.save_work(
        ReadWork(source=wanted, attempts=quality.attempts), CancellationToken()
    )
    saved.failed(
        UnresolvedRead(
            source=wanted,
            attempts=quality.attempts,
            observations=originals,
            unresolved=(wanted,),
            assessed=True,
            recovering=True,
        ),
        CancellationToken(),
    )
    previous_snapshot = store.snapshot()
    reader = SecureReader(
        NoReadSession(source.layout), source.info, AVAILABLE, settings, saved=saved
    )

    recovered = reader.read(SectorAddress(0), SectorCount(1), CancellationToken())

    assert recovered.pcm == PCM[:2352]
    assert reader.report.attempts == reader.report.independent_reads == 0
    assert not store.snapshot().attempts
    previous = store.snapshot().previous_read
    assert previous is not None
    assert previous.attempts == len(previous.observations) == quality.attempts
    assert previous_snapshot.attempts[0].assessed
    assert previous_snapshot.attempts[0].attempts == quality.attempts
