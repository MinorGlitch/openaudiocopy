"""Replacing pending PCM keeps counts independent of the source-report limit."""

import pytest
from core.test_complete_replacement_review import (
    AVAILABLE,
    DRIVE,
    EXPECTED,
    LAYOUT,
    ChangingMajority,
)

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.extraction.secure import reader as module
from openaudiocopy.core.models.recovery import (
    FragmentSource,
    ReconstructedSpan,
    RecoveryQuality,
    SecureSettings,
)
from openaudiocopy.core.models.units import (
    SampleFramePosition,
    SampleRange,
    SectorAddress,
    SectorCount,
)


def extent(first: int, last: int) -> SampleRange:
    return SampleRange(SampleFramePosition(first), SampleFramePosition(last))


def span(first: int, last: int) -> ReconstructedSpan:
    return ReconstructedSpan(
        source=extent(first, last),
        observations=(FragmentSource(1, 0, first * 2),),
    )


def test_replacement_count_remains_exact_when_source_details_are_full(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(module, "MAX_RECORDED_SPANS", 1)
    with DRIVE.open(LAYOUT.media_id) as native:
        session = ChangingMajority(native, 64, slip=True)
        reader = module.SecureReader(
            session,
            DRIVE.info,
            AVAILABLE,
            SecureSettings(quality=RecoveryQuality.HIGH, align_reads=False),
        )
        result = reader.read(SectorAddress(8), SectorCount(1), CancellationToken())

    assert result.pcm == EXPECTED
    assert reader.report.attempts == 64
    assert reader.report.reconstructed_frames == 588
    assert len(reader.report.reconstructed_spans) <= 1
    assert reader.report.omitted_source_spans > 0
    # Later overlap reads can still invalidate this last returned sector.
    assert reader._statistics.pending_reconstructed == [extent(8 * 588, 9 * 588)]
    assert reader._statistics.retained_tail == extent(8 * 588, 9 * 588)


def test_returning_one_child_retains_unreturned_sibling_counts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(module, "MAX_RECORDED_SPANS", 1)
    statistics = module._ReadStatistics()
    statistics.reconstructed_block((span(0, 100), span(110, 180), span(200, 300)))
    assert statistics.reconstructed_frames == 270
    assert statistics.omitted_source_spans == 2

    statistics.release_source(extent(0, 100))
    statistics.discard_source(extent(100, 200))
    assert statistics.reconstructed_frames == 200
    assert statistics.pending_reconstructed == [extent(200, 300)]
    assert statistics.reconstructed == [span(0, 100)]

    statistics.reconstructed_block((span(100, 200),))
    statistics.release_source(extent(100, 250))
    assert statistics.reconstructed_frames == 300
    assert statistics.pending_reconstructed == [extent(250, 300)]
    statistics.discard_source(extent(250, 300))
    assert statistics.reconstructed_frames == 250
    assert not statistics.pending_reconstructed
