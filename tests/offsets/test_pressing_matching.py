"""Shifted v1 comparisons preserve fixed v2 and do not sum database records."""

import random
import struct
from dataclasses import replace

import pytest
from core.test_accuraterip_extraction import FRAMES, disc

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.models.units import SampleFrameCount
from openaudiocopy.core.verification.accuraterip.disc import disc_id
from openaudiocopy.core.verification.accuraterip.records import (
    AccurateRipDatabase,
    TrackRecord,
)
from openaudiocopy.core.verification.accuraterip.service import AccurateRipVerifier
from openaudiocopy.core.verification.accuraterip.snapshot import (
    AccurateRipSnapshot,
    LookupStatus,
)


def scalar(words: list[int], offset: int, version: int) -> int:
    values = words[2939 + offset : 2939 + offset + FRAMES]
    products = ((index + 1) * value for index, value in enumerate(values))
    if version == 1:
        return sum(products) & 0xFFFFFFFF
    return (
        sum((product & 0xFFFFFFFF) + (product >> 32) for product in products)
        & 0xFFFFFFFF
    )


@pytest.mark.parametrize("shifted_v2_only", [False, True])
def test_fixed_v2_and_shifted_v1_are_distinct(shifted_v2_only: bool) -> None:
    layout = disc().layout
    identity = disc_id(layout)
    track = layout.tracks[1]
    rng = random.Random(3909)
    words = [rng.randrange(2**32) for _ in range(FRAMES + 5878)]
    pcm = struct.pack(f"<{len(words)}I", *words)
    records = (
        (TrackRecord(8, scalar(words, 113, 2), 0),)
        if shifted_v2_only
        else (
            TrackRecord(8, scalar(words, 0, 2), 0),
            TrackRecord(6, scalar(words, 113, 1), 0),
            TrackRecord(9, scalar(words, 113, 1), 0),
            TrackRecord(0, scalar(words, -47, 1), 0),
        )
    )
    database = AccurateRipDatabase(identity, ((), records, ()), "fixture", len(records))
    verifier = AccurateRipVerifier(
        layout,
        None,
        enabled=True,
        snapshot=AccurateRipSnapshot(
            identity, LookupStatus.AVAILABLE, "fixture", database
        ),
    )
    fixed = verifier.accumulator(track, SampleFrameCount(FRAMES))
    shifted = verifier.pressing_accumulator(track, SampleFrameCount(FRAMES))
    assert fixed is not None and shifted is not None
    fixed.update(pcm[2939 * 4 : (2939 + FRAMES) * 4])
    shifted.update(track.start * 588 - 2939, pcm)
    original = verifier.verify(track, fixed.digest())
    result = verifier.verify(track, fixed.digest(), pressings=shifted)
    assert replace(result, pressings=None) == original
    assert result.pressings is not None and result.pressings.complete
    if shifted_v2_only:
        assert result.status == "Mismatched"
        assert not result.pressing_verified
    else:
        assert result.status == "Verified"
        assert [(m.version, m.confidence) for m in result.matches] == [(2, 8)]
        assert [(m.offset_frames, m.confidence) for m in result.pressings.matches] == [
            (113, 9)
        ]

    class StopDuringSearch(CancellationToken):
        checks = 0

        def check(self) -> None:
            self.checks += 1
            if self.checks == 5:
                self.cancel()
            super().check()

    with pytest.raises(JobCancelled):
        verifier.verify(
            track, fixed.digest(), pressings=shifted, cancel=StopDuringSearch()
        )
