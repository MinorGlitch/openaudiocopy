"""What a secure reader tells its caller while it reads."""

from collections.abc import Callable

from openaudiocopy.core.models.recovery import (
    RECOVERY_ROUND,
    ReadObservation,
    RecoveryPhase,
    RecoveryProgress,
    SecureSettings,
)
from openaudiocopy.core.models.units import SampleRange

from .commands import Commands


class Reporter:
    """Report progress, and observations by which the drive may be slowed."""

    def __init__(
        self,
        settings: SecureSettings,
        commands: Commands,
        progress: Callable[[RecoveryProgress], None] | None,
        observe: Callable[[ReadObservation], bool] | None,
    ) -> None:
        self._settings = settings
        self._commands = commands
        self._progress = progress
        self._observe = observe
        self._attempt_limit = (
            settings.clean_reads + settings.quality.rounds * RECOVERY_ROUND
        )
        # Commands issued before the latest speed change.
        self._speed_changed_at = 0

    def progress(
        self,
        source: SampleRange,
        rereads: int,
        open_frames: int,
        phase: RecoveryPhase,
    ) -> None:
        if self._progress is None:
            return

        self._progress(
            RecoveryProgress(
                source=source,
                attempt=rereads,
                limit=self._settings.quality.rounds * RECOVERY_ROUND,
                open_frames=open_frames,
                phase=phase,
            )
        )

    def observation(
        self,
        source: SampleRange,
        *,
        first_command: int,
        attempt: int,
        rounds: int,
        read_errors: int,
        open_frames: int,
        settled: bool,
        limit: int | None = None,
        sweep: bool = False,
    ) -> None:
        """Report reads from the `first_command`-th command on.

        Commands are counted from one. The drive's speed may change before
        the next command.
        """
        if self._observe is None:
            return

        observation = ReadObservation(
            source=source,
            attempt=attempt,
            limit=self._attempt_limit if limit is None else limit,
            rounds=rounds,
            read_errors=read_errors,
            open_frames=open_frames,
            settled=settled,
            at_current_speed=first_command > self._speed_changed_at,
            sweep=sweep,
        )
        if self._observe(observation):
            self._speed_changed_at = self._commands.issued
