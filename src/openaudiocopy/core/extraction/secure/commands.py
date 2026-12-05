"""The secure reader's read commands, and what each operation issued."""

from dataclasses import dataclass

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import (
    CachePreparationError,
    DeviceError,
    ReadBlock,
    ReadSession,
)
from openaudiocopy.core.extraction.sequential import (
    ShortReadError,
    retryable_read_failure,
    validate_read,
)
from openaudiocopy.core.models.units import SectorAddress, SectorCount


@dataclass(slots=True)
class Tally:
    """The commands one reading operation issued and how they failed."""

    commands: int = 0
    # Commands that gave no audio because they failed.
    errors: int = 0
    # Of those, the ones whose cache could not be cleared first, so the audio
    # command itself was never issued.
    clearing_failures: int = 0
    # The ordinal of the first of them, counted from one; zero before any.
    first_command: int = 0

    @property
    def drive_failures(self) -> int:
        """Failed commands that the drive itself failed."""
        return self.errors - self.clearing_failures

    def add(self, other: Tally) -> None:
        """Count another operation's commands as this one's too."""
        self.commands += other.commands
        self.errors += other.errors
        self.clearing_failures += other.clearing_failures
        if not self.first_command:
            self.first_command = other.first_command


@dataclass(slots=True)
class CommandCounts:
    """Every command a reader issued, for its report."""

    issued: int = 0
    errors: int = 0
    clearing_failures: int = 0
    nonfresh_reads: int = 0
    c2_marked_frames: int = 0


class Commands:
    """Issue read commands, counting each in the reader's totals and in the
    tally of the operation that issued it."""

    def __init__(
        self, session: ReadSession, *, bypass_cache: bool, use_c2: bool
    ) -> None:
        self._session = session
        self._bypass_cache = bypass_cache
        self._use_c2 = use_c2
        self.counts = CommandCounts()

    @property
    def issued(self) -> int:
        return self.counts.issued

    def issue(
        self,
        first: SectorAddress,
        total: SectorCount,
        cancel: CancellationToken,
        tally: Tally | None = None,
    ) -> ReadBlock | None:
        """Issue one command; a failed or cached response is not a read."""
        cancel.check()
        counts = self.counts
        counts.issued += 1
        if tally is not None:
            tally.commands += 1
            if not tally.first_command:
                tally.first_command = counts.issued

        try:
            block = self._session.read(
                first,
                total,
                cancel,
                bypass_cache=self._bypass_cache,
                c2=self._use_c2,
            )
            validate_read(block, first, total, self._session.layout.media_id)
        except (DeviceError, ShortReadError) as error:
            if not retryable_read_failure(error):
                raise
            clearing = isinstance(error, CachePreparationError)
            counts.errors += 1
            counts.clearing_failures += clearing
            if tally is not None:
                tally.errors += 1
                tally.clearing_failures += clearing
            return None

        if not block.fresh:
            counts.nonfresh_reads += 1
            return None

        if block.c2_masks is not None:
            counts.c2_marked_frames += sum(map(bool, block.c2_masks))
        return block
