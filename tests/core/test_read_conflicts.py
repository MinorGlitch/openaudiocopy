"""Bounded historical evidence may broaden coverage but must never forget a dispute."""

import random

from openaudiocopy.core.extraction.conflicts import MAX_CONFLICT_RANGES, ReadConflicts
from openaudiocopy.core.models.recovery import RecoveryReport
from openaudiocopy.core.models.units import SampleFramePosition, SampleRange
from openaudiocopy.persistence.records import RecordCodec


def test_fragmented_out_of_order_history_remains_covered_after_round_trip() -> None:
    positions = list(range(0, (MAX_CONFLICT_RANGES + 1) * 3, 3))
    random.Random(83).shuffle(positions)
    history = ReadConflicts()
    for index in range(0, len(positions), 100):
        history.include(
            tuple(
                SampleRange(SampleFramePosition(frame), SampleFramePosition(frame + 1))
                for frame in positions[index : index + 100]
            )
        )
        assert len(history.ranges) <= MAX_CONFLICT_RANGES

    report = history.add_to(RecoveryReport())
    codec = RecordCodec(RecoveryReport)
    restored = codec.decode(codec.encode(report), RecoveryReport)
    assert restored.conflicting_ranges_compacted
    assert all(
        any(span.start <= frame < span.end for span in restored.conflicting_read_ranges)
        for frame in positions
    )
    assert restored.conflicting_read_ranges == (
        SampleRange(SampleFramePosition(0), SampleFramePosition(max(positions) + 1)),
    )


def test_combining_reports_retains_compaction_and_disjoint_later_conflicts() -> None:
    previous = RecoveryReport(
        conflicting_read_ranges=(
            SampleRange(SampleFramePosition(10), SampleFramePosition(20)),
        ),
        conflicting_ranges_compacted=True,
    )
    current = ReadConflicts()
    current.include((SampleRange(SampleFramePosition(30), SampleFramePosition(31)),))
    combined = current.add_to(previous)
    assert combined.conflicting_ranges_compacted
    assert combined.conflicting_read_ranges == (
        *previous.conflicting_read_ranges,
        *current.ranges,
    )
