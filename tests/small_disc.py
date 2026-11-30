"""A one-track virtual disc whose audio is known independently of any read."""

import struct

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import ReadBlock, ReadSession
from openaudiocopy.core.models.disc import DiscLayout, DiscTrack
from openaudiocopy.core.models.recovery import RecoveryQuality, SecureSettings
from openaudiocopy.core.models.units import (
    SampleFramePosition,
    SampleRange,
    SectorAddress,
    SectorCount,
)
from openaudiocopy.devices.virtual import MemoryPcm, ReadFault, VirtualDrive

SECTORS = 12
PCM = b"".join(
    struct.pack("<I", ((i + 1) * 0x9E3779B9) & 0xFFFFFFFF) for i in range(SECTORS * 588)
)
AVAILABLE = SampleRange(SampleFramePosition(0), SampleFramePosition(SECTORS * 588))
LOW = SecureSettings(RecoveryQuality.LOW)


def drive(faults: tuple[ReadFault, ...] = ()) -> VirtualDrive:
    layout = DiscLayout(
        "secure-fixture",
        (DiscTrack(1, SectorAddress(0), SectorAddress(SECTORS)),),
        SectorAddress(SECTORS),
    )
    return VirtualDrive(layout, MemoryPcm(PCM), faults=faults)


class RecordingSession:
    """Pass every command to the drive and keep its start and sector count."""

    def __init__(self, session: ReadSession) -> None:
        self.session = session
        self.layout = session.layout
        self.requests: list[tuple[int, int]] = []

    def read(
        self,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
        *,
        bypass_cache: bool = False,
        c2: bool = False,
    ) -> ReadBlock:
        self.requests.append((start, count))
        return self.session.read(start, count, cancel, bypass_cache=bypass_cache, c2=c2)
