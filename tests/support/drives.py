"""Virtual drives with gaps or unreadable sectors, and session recorders."""

import struct
from collections.abc import Generator
from contextlib import contextmanager

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import (
    AudioDrive,
    DeviceError,
    DeviceErrorCode,
    ReadBlock,
    ReadSession,
)
from openaudiocopy.core.models.disc import DiscLayout, DiscTrack, DriveInfo, TrackIndex
from openaudiocopy.core.models.units import SectorAddress, SectorCount
from openaudiocopy.devices.virtual import MemoryPcm, ReadFault, VirtualDrive


def gap_drive(*, faults: tuple[ReadFault, ...] = ()) -> VirtualDrive:
    layout = DiscLayout(
        "gap-test",
        (
            DiscTrack(
                1,
                SectorAddress(2),
                SectorAddress(5),
                indices=(TrackIndex(0, SectorAddress(0)),),
            ),
            DiscTrack(
                2,
                SectorAddress(5),
                SectorAddress(8),
                indices=(TrackIndex(0, SectorAddress(4)),),
            ),
            DiscTrack(3, SectorAddress(8), SectorAddress(10)),
        ),
        SectorAddress(10),
    )
    data = bytearray(10 * 2352)
    # Only right-channel audio, including the last frame of a one-sector gap.
    struct.pack_into("<hh", data, (5 * 588 - 1) * 4, 0, -32768)
    return VirtualDrive(layout, MemoryPcm(bytes(data)), faults=faults)


class UnreadableSectors:
    """Fail every command that covers one of the given sectors."""

    def __init__(self, session: ReadSession, unreadable: range) -> None:
        self._session = session
        self._unreadable = unreadable

    @property
    def layout(self) -> DiscLayout:
        return self._session.layout

    def read(
        self,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
        *,
        bypass_cache: bool = False,
        c2: bool = False,
    ) -> ReadBlock:
        if start < self._unreadable.stop and self._unreadable.start < start + count:
            raise DeviceError(DeviceErrorCode.READ_FAILED, "Unreadable sector")
        return self._session.read(
            start, count, cancel, bypass_cache=bypass_cache, c2=c2
        )


class UnreadableSectorsDrive:
    """A drive that cannot read some sectors of its disc.

    A `ReadFault` fails the command with a given ordinal, wherever that
    command reads. This damage belongs to the sectors instead, so it also
    meets the commands a reader issues once it reads them one at a time.
    """

    def __init__(self, drive: AudioDrive, unreadable: range) -> None:
        self._drive = drive
        self._unreadable = unreadable

    @property
    def info(self) -> DriveInfo:
        return self._drive.info

    @property
    def layout(self) -> DiscLayout:
        return self._drive.layout

    @contextmanager
    def open(
        self, media_id: str, *, cancel: CancellationToken | None = None
    ) -> Generator[ReadSession]:
        with self._drive.open(media_id, cancel=cancel) as session:
            yield UnreadableSectors(session, self._unreadable)


class CommandLog:
    """Record the commands a reader issues to its session."""

    def __init__(self, session: ReadSession) -> None:
        self._session = session
        self.commands: list[tuple[int, int]] = []

    @property
    def layout(self) -> DiscLayout:
        return self._session.layout

    def read(
        self,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
        *,
        bypass_cache: bool = False,
        c2: bool = False,
    ) -> ReadBlock:
        self.commands.append((start, count))
        return self._session.read(
            start, count, cancel, bypass_cache=bypass_cache, c2=c2
        )


class WaitRecordingToken(CancellationToken):
    """Record each requested wait instead of sleeping."""

    def __init__(self) -> None:
        super().__init__()
        self.waits: list[float] = []

    def wait(self, seconds: float) -> None:
        self.check()
        self.waits.append(seconds)
