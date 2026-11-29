"""A warning for a different byte cannot establish selective C2 reporting."""

import random
from typing import cast

import pytest

from openaudiocopy.core.models.units import SectorAddress
from openaudiocopy.devices.hardware.capabilities import CacheMethod, CacheRule
from openaudiocopy.devices.hardware.detection import c2
from openaudiocopy.devices.hardware.detection.io import Observation
from openaudiocopy.devices.hardware.detection.io import Samples as DetectionSamples
from openaudiocopy.devices.hardware.detection.model import Outcome


@pytest.mark.parametrize(
    "mask, expected", [(8, Outcome.YES), (4, Outcome.NO), (1, Outcome.NO)]
)
def test_reliability_requires_warning_on_the_differing_byte(
    mask: int,
    expected: Outcome,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pcm = random.Random(190815).randbytes(4 * 2352)

    class Samples:
        maximum = 4

        def independent(
            self,
            target: SectorAddress,
            count: int,
            rule: CacheRule,
            *,
            c2: bool = False,
        ) -> Observation:
            if not c2:
                return Observation(pcm, None, 0)
            data = bytearray(pcm)
            data[1200] ^= 0x55
            masks = bytearray(len(pcm) // 4)
            masks[300] = mask
            return Observation(bytes(data), bytes(masks), 0)

    monkeypatch.setattr(c2, "audio_targets", lambda _: (0, 10))
    rule = CacheRule(CacheMethod.UNCACHED)

    result = c2.detect_reliability(cast(DetectionSamples, Samples()), rule, rule)

    assert result.outcome == expected
