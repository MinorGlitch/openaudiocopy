"""Autodetect read command: find the command a drive reads audio with.

As EAC does, each candidate reads 27 sectors at the start of an audio track at
least 2000 sectors long, and again 300 sectors later. A candidate that returns
audio which is not all silence is the drive's command. When every candidate
returns only silence there, the first one that read at all is taken, since a
quiet track start proves nothing either way.

The standard commands come first. Vendor commands are tried last, only when
the user allows them: on another maker's drive a vendor opcode can mean
something else.
"""

from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode, ReadBlock
from openaudiocopy.core.models.disc import DiscLayout, TrackKind
from openaudiocopy.core.models.read_command import ReadMethod
from openaudiocopy.core.models.units import SectorAddress, SectorCount

PROBE_SECTORS = SectorCount(27)
# EAC's second position on the same track, past a quiet start.
SECOND_PROBE = 300
# A track this long has room for both probe positions.
PROBE_TRACK_SECTORS = 2000


class MethodSession(Protocol):
    """What autodetect needs of a drive session."""

    @property
    def layout(self) -> DiscLayout: ...

    def use_read_method(
        self, method: ReadMethod, cancel: CancellationToken
    ) -> None: ...

    def read(
        self, start: SectorAddress, count: SectorCount, cancel: CancellationToken
    ) -> ReadBlock: ...


class TrialResult(StrEnum):
    AUDIO = "Read audio"
    SILENCE = "Read only silence"
    REFUSED = "Refused"


@dataclass(frozen=True, slots=True)
class MethodTrial:
    method: ReadMethod
    result: TrialResult
    reason: str = ""


@dataclass(frozen=True, slots=True)
class MethodDetection:
    """The command found, and how every candidate fared."""

    method: ReadMethod | None
    trials: tuple[MethodTrial, ...]


def probe_position(layout: DiscLayout) -> SectorAddress:
    """The start of the first audio track long enough to probe twice."""
    audio = [track for track in layout.tracks if track.kind == TrackKind.AUDIO]
    if not audio:
        raise DeviceError(DeviceErrorCode.UNSUPPORTED, "The disc has no audio track")
    for track in audio:
        if track.end - track.start >= PROBE_TRACK_SECTORS:
            return SectorAddress(track.start)
    raise DeviceError(
        DeviceErrorCode.UNSUPPORTED,
        "Autodetect needs an audio track of at least 2000 sectors (27 seconds)",
    )


def detect_read_method(
    session: MethodSession,
    candidates: tuple[ReadMethod, ...],
    cancel: CancellationToken,
    progress: Callable[[ReadMethod], None] | None = None,
) -> MethodDetection:
    start = probe_position(session.layout)
    trials: list[MethodTrial] = []
    for method in candidates:
        cancel.check()
        if progress is not None:
            progress(method)
        trials.append(_try(session, method, start, cancel))
        if trials[-1].result == TrialResult.AUDIO:
            return MethodDetection(method, tuple(trials))

    read = [trial.method for trial in trials if trial.result == TrialResult.SILENCE]
    return MethodDetection(read[0] if read else None, tuple(trials))


def _try(
    session: MethodSession,
    method: ReadMethod,
    start: SectorAddress,
    cancel: CancellationToken,
) -> MethodTrial:
    try:
        session.use_read_method(method, cancel)
        for position in (start, SectorAddress(start + SECOND_PROBE)):
            block = session.read(position, PROBE_SECTORS, cancel)
            if block.pcm.count(0) != len(block.pcm):
                return MethodTrial(method, TrialResult.AUDIO)
    except DeviceError as error:
        if error.code in (DeviceErrorCode.MEDIA_CHANGED, DeviceErrorCode.NO_MEDIA):
            raise
        return MethodTrial(method, TrialResult.REFUSED, str(error))
    return MethodTrial(method, TrialResult.SILENCE)
