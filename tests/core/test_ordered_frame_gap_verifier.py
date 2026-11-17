"""Ordered slots do not establish both unknown words of an original frame."""

import random

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import ReadBlock
from openaudiocopy.core.extraction.secure.alignment import align_read
from openaudiocopy.core.extraction.secure.checks import check_recovery
from openaudiocopy.core.models.units import (
    SampleFramePosition,
    SampleRange,
    SectorAddress,
)


def test_ordered_frame_does_not_place_a_compensated_slip_between_short_flanks() -> None:
    pcm = random.Random(92180).randbytes(1176 * 4)
    observations = []
    for index in range(16):
        masks = bytearray(1176)
        # These warnings prevent a clean long left anchor, while equality still
        # establishes the neighboring words and nine copies establish ordering.
        for frame in (64, 72, 80, 88, 96):
            masks[frame] = 15
        observed = bytearray(pcm)
        if index < 9:
            masks[100] = 15
        else:
            # Omit the first word and repeat the following word, preserving
            # packet length and the correctly positioned neighboring frames.
            observed[400:404] = pcm[402:406]
        observations.append(
            ReadBlock(
                media_id="compensated-frame-slip",
                start=SectorAddress(0),
                pcm=bytes(observed),
                acquisition_id=index + 1,
                fresh=True,
                c2_masks=bytes(masks),
            )
        )
    wanted = SampleRange(SampleFramePosition(0), SampleFramePosition(588))
    cancel = CancellationToken()
    candidates = [
        candidate
        for block in observations
        if (candidate := align_read(block, wanted, None, 588, cancel)) is not None
    ]

    result = check_recovery(
        observations,
        candidates,
        wanted,
        None,
        cancel,
        align_reads=False,
        inherited_reads=1,
    )

    selected = {
        part.start + frame: part.pcm[frame * 4 : (frame + 1) * 4]
        for part in result.agreement.confirmed
        for frame in range(part.frames)
    }
    assert len(selected) == 582
    assert 100 not in selected
    assert all(
        value == pcm[frame * 4 : (frame + 1) * 4] for frame, value in selected.items()
    )
    assert all(
        not span.source.start <= 100 < span.source.end for span in result.sources
    )
