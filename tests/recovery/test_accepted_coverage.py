"""Progress counts current accepted audio, independently of candidate storage."""

from pathlib import Path

import pytest
from core.test_secure_reader import PCM, drive

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.extraction.samples import PcmBlock
from openaudiocopy.core.models.operation import ReadPass
from openaudiocopy.core.models.units import (
    SampleFramePosition,
    SampleRange,
    SectorAddress,
)
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.outputs import saved_audio


def span(first: int, last: int) -> SampleRange:
    return SampleRange(SampleFramePosition(first), SampleFramePosition(last))


def test_coverage_excludes_candidates_and_other_pass_without_loading_pcm(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = drive()
    plan = make_plan(
        source.info, source.layout, [1], {}, tmp_path, ExtractionSettings()
    )
    store = saved_audio.SavedAudioStore.create(plan, tmp_path)
    copy = store.reading(ReadPass.COPY, 1)
    test = store.reading(ReadPass.TEST, 1)
    token = CancellationToken()
    copy.save_confirmed(
        (
            PcmBlock(SampleFramePosition(0), PCM[:40], observed=True),
            PcmBlock(SampleFramePosition(20), PCM[80:120], observed=True),
        ),
        token,
    )
    copy.save(SectorAddress(0), PCM[:2352], token, unresolved=(span(10, 20),))
    test.save_confirmed(
        (PcmBlock(SampleFramePosition(0), PCM[:160], observed=True),),
        token,
    )

    def no_pcm(*_args: object, **_kwargs: object) -> bytes:
        pytest.fail("Coverage calculation loaded PCM")

    with monkeypatch.context() as guard:
        guard.setattr(saved_audio, "_read", no_pcm)
        assert copy.accepted_ranges(span(5, 25), token) == (span(5, 10), span(20, 25))
        assert test.accepted_ranges(span(5, 25), token) == (span(5, 25),)

    copy.invalidate_accepted(span(7, 23), token)
    assert copy.accepted_ranges(span(5, 25), token) == (span(5, 7), span(23, 25))
    assert test.accepted_ranges(span(5, 25), token) == (span(5, 25),)
    token.cancel()
    with pytest.raises(JobCancelled):
        store.reading(ReadPass.COPY, 2).accepted_ranges(span(0, 40), token)
