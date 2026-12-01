"""A scripted OS connection, independent of virtual-drive recovery simulation."""

import random
from collections.abc import Callable

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode
from openaudiocopy.core.models.disc import DriveInfo
from openaudiocopy.core.models.units import SectorAddress, SectorCount
from openaudiocopy.devices.hardware.capabilities import HardwareIdentity
from openaudiocopy.devices.hardware.interfaces import (
    AudioTransfer,
    DeviceListing,
    MediaSnapshot,
)


def msf(lba: int) -> bytes:
    absolute = lba + 150
    return bytes((absolute // 4500, absolute // 75 % 60, absolute % 75))


def full_toc(
    tracks: tuple[tuple[int, int, bool], ...] = ((1, 0, False), (2, 4, False)),
    *,
    lead_out: int = 8,
) -> bytes:
    descriptors = [
        bytes.fromhex("01 10 00 a0 00 00 00 00") + bytes((tracks[0][0], 0, 0)),
        bytes.fromhex("01 10 00 a1 00 00 00 00") + bytes((tracks[-1][0], 0, 0)),
        bytes.fromhex("01 10 00 a2 00 00 00 00") + msf(lead_out),
    ]
    for number, start, data in tracks:
        descriptors.append(
            bytes((1, 0x14 if data else 0x10, 0, number, 0, 0, 0, 0)) + msf(start)
        )

    payload = b"".join(descriptors)
    return (len(payload) + 2).to_bytes(2, "big") + b"\x01\x01" + payload


class FakeBackend:
    def __init__(self) -> None:
        self.info = DriveInfo(
            "fake:optical-1",
            "Scripted optical drive",
            False,
            max_read_sectors=SectorCount(4),
            supports_c2=True,
            supports_cache_bypass=True,
            supports_fresh_reads=True,
        )
        self.snapshot = MediaSnapshot("insertion-1", full_toc())
        self.raw = random.Random(93474).randbytes(8 * 2352)
        self.connections: list[FakeConnection] = []
        self.after_read: Callable[[], None] = lambda: None
        self.transfer_override: AudioTransfer | None = None
        self.error: DeviceErrorCode | None = None
        self.reads = 0
        self.identity: HardwareIdentity | None = None

    def discover(self, cancel: CancellationToken) -> tuple[DeviceListing, ...]:
        cancel.check()
        return (DeviceListing(self.info, True),)

    def connect(self, identifier: str, cancel: CancellationToken) -> FakeConnection:
        cancel.check()
        if identifier != self.info.identifier:
            raise DeviceError(DeviceErrorCode.DISCONNECTED, "Disconnected")

        connection = FakeConnection(self)
        self.connections.append(connection)
        return connection


class FakeConnection:
    def __init__(self, backend: FakeBackend) -> None:
        self.backend = backend
        self.closed = False

    @property
    def info(self) -> DriveInfo:
        return self.backend.info

    def identity(self, cancel: CancellationToken) -> HardwareIdentity | None:
        cancel.check()
        return self.backend.identity

    def media(self, cancel: CancellationToken) -> MediaSnapshot:
        cancel.check()
        if self.backend.error:
            raise DeviceError(self.backend.error, "Scripted device error")

        return self.backend.snapshot

    def read_audio(
        self,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
        *,
        bypass_cache: bool,
        c2: bool,
    ) -> AudioTransfer:
        cancel.check()
        self.backend.reads += 1
        data = self.backend.raw[start * 2352 : (start + count) * 2352]
        if c2:
            data = b"".join(
                data[i : i + 2352] + bytes(294) for i in range(0, len(data), 2352)
            )

        self.backend.after_read()
        if self.backend.transfer_override is not None:
            return self.backend.transfer_override

        return AudioTransfer(data, c2_pointers=c2, fresh=self.info.supports_fresh_reads)

    def close(self) -> None:
        assert not self.closed
        self.closed = True
