"""The cache test on a drive that reads on while it answers from its cache.

A USB DVD writer (firmware JQ3M) kept reading past a command for as long as
the next commands needed no seek. Measured on Linux, a reset ending 32
sectors before the target was followed by a short cached read, and in about a
quarter of the tries the drive had read on into the target by then. The
cache test took that fresh read-ahead for a reset that left the target cached
and rejected read-ahead margins the drive's rips did not need.
"""

from support.scripted_drive import DetectionBackend, SectorCache, StreamingCache

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.devices.hardware import HardwareService
from openaudiocopy.devices.hardware.detection.model import (
    CacheTimingStage,
    DriveDetection,
    Outcome,
)
from openaudiocopy.devices.hardware.detection.run import detect


def detected(*, capacity: int, reads_on: int) -> DriveDetection:
    backend = DetectionBackend()
    index = next(
        index
        for index, behaviour in enumerate(backend.behaviours)
        if isinstance(behaviour, SectorCache)
    )
    backend.behaviours[index] = StreamingCache(capacity, reads_on)
    token = CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, token)
    return detect(drive, token, clock=backend.clock)


def test_read_ahead_after_the_reset_does_not_reject_a_margin() -> None:
    # The 40 sectors read on pass any margin up to 32 from a nearer reset.
    result = detected(capacity=48, reads_on=40)

    assert result.cache.caching.outcome == Outcome.YES
    assert result.cache.rule is not None
    assert result.cache.rule.eviction_sectors == 32
    assert result.cache.rule.read_ahead_sectors == 8
    resident = [
        timing
        for timing in result.cache.timings
        if timing.stage == CacheTimingStage.RESIDENT_WINDOW
    ]
    assert resident
    assert all(timing.passed for timing in resident)
