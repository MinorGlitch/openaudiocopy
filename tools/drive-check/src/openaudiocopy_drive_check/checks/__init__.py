"""Every test of the bench, in the matrix's order."""

from ..model import DriveTest
from . import (
    c2,
    detection,
    discovery,
    edges,
    gaps,
    metadata,
    offsets,
    read_commands,
    reading,
    speed,
    tray,
    writing,
)

ALL_TESTS: tuple[DriveTest, ...] = (
    *discovery.TESTS,
    *reading.TESTS,
    *read_commands.TESTS,
    *edges.TESTS,
    *detection.TESTS,
    *offsets.TESTS,
    *gaps.TESTS,
    *metadata.TESTS,
    *speed.TESTS,
    *tray.TESTS,
    *c2.TESTS,
    *writing.TESTS,
)

if len({test.key for test in ALL_TESTS}) != len(ALL_TESTS):
    raise RuntimeError("Every Drive Check test needs its own key")
