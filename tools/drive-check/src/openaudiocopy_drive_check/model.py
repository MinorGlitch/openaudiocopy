"""The test bench's tests, their safety classes and their results."""

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import TYPE_CHECKING

from openaudiocopy.core.control import CancellationToken

if TYPE_CHECKING:
    from .context import CheckContext


class Group(StrEnum):
    DISCOVERY = "Discovery & media"
    READING = "Reading"
    READ_COMMANDS = "Read commands"
    EDGES = "Edges/overread"
    DETECTION = "Detection"
    OFFSETS = "Offsets/AccurateRip"
    GAPS = "Gaps/hidden audio"
    METADATA = "Metadata (CD-Text/ISRC/MCN)"
    SPEED = "Speed"
    TRAY = "Tray"
    C2 = "C2"
    WRITING = "Writing"


class Safety(StrEnum):
    # Only reads from the drive and the disc.
    READ_ONLY = "Read-only"
    # Changes the drive's state or the disc, or prompts the user.
    CHANGES_DRIVE = "Changes drive"


class Status(StrEnum):
    NOT_RUN = "Not run"
    RUNNING = "Running"
    PASSED = "Passed"
    FAILED = "Failed"
    SKIPPED = "Skipped"
    NOT_SUPPORTED = "Not supported"
    CANCELLED = "Cancelled"


@dataclass(frozen=True, slots=True)
class Outcome:
    """What one test found: its status, a line for the matrix and the facts."""

    status: Status
    detail: str
    facts: Mapping[str, object] = field(default_factory=dict)


class NotSupported(Exception):
    """This drive, disc or system cannot do what the test exercises."""


class Skipped(Exception):
    """The test cannot run now: no disc, a wrong kind of disc, online use off."""


type DriveTestRun = Callable[[CheckContext, CancellationToken], Outcome]
type DriveReady = Callable[[CheckContext], bool]


def always_ready(_context: CheckContext) -> bool:
    return True


@dataclass(frozen=True, slots=True)
class DriveTest:
    key: str
    group: Group
    name: str
    description: str
    run: DriveTestRun
    safety: Safety = Safety.READ_ONLY
    # What a test that changes the drive does, asked before it runs.
    confirmation: str = ""
    # A test that must run first when this one is not ready, by its key.
    needs: str = ""
    ready: DriveReady = always_ready

    def __post_init__(self) -> None:
        if (self.safety == Safety.CHANGES_DRIVE) != bool(self.confirmation):
            raise ValueError(
                "A test that changes the drive needs a confirmation, "
                "and only such a test has one"
            )

    @property
    def safe(self) -> bool:
        return self.safety == Safety.READ_ONLY


@dataclass(frozen=True, slots=True)
class DriveTestResult:
    """One test's latest result, as the matrix and the report show it."""

    test: DriveTest
    outcome: Outcome = Outcome(Status.NOT_RUN, "")
    seconds: float | None = None
