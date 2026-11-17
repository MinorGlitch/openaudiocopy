"""Independent speed-sensitive PCM fixture behind the hardware session."""

from collections.abc import Callable

from hardware.fakes import FakeBackend, FakeConnection

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode
from openaudiocopy.core.models.drive_speed import CD_RATE_KBPS, DriveSpeed
from openaudiocopy.core.models.units import SectorAddress, SectorCount
from openaudiocopy.devices.hardware.interfaces import AudioTransfer


class SpeedBackend(FakeBackend):
    def __init__(self) -> None:
        super().__init__()
        self.rate = 24 * CD_RATE_KBPS
        self.requests: list[int | None] = []
        self.query_error: DeviceErrorCode | None = None
        self.set_error: DeviceErrorCode | None = None
        self.ignore = False
        self.sensitive = False
        self.pcm_conflicts = False
        self.conflict_reads = 0
        self.fresh = True
        self.after_speed: Callable[[], None] = lambda: None

    def connect(self, identifier: str, cancel: CancellationToken) -> SpeedConnection:
        connection = SpeedConnection(self)
        self.connections.append(connection)
        return connection


class SpeedConnection(FakeConnection):
    def __init__(self, backend: SpeedBackend) -> None:
        super().__init__(backend)
        self.source = backend

    def read_speed(self, cancel: CancellationToken) -> DriveSpeed:
        cancel.check()
        if self.source.query_error:
            raise DeviceError(self.source.query_error, "Scripted query error")
        return DriveSpeed(current_kbps=self.source.rate, maximum_kbps=48 * CD_RATE_KBPS)

    def set_read_speed(self, kbps: int | None, cancel: CancellationToken) -> None:
        cancel.check()
        self.source.requests.append(kbps)
        if self.source.set_error:
            raise DeviceError(self.source.set_error, "Scripted set error")
        if not self.source.ignore:
            self.source.rate = 24 * CD_RATE_KBPS if kbps is None else kbps
        self.source.after_speed()
        cancel.check()

    def read_audio(
        self,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
        *,
        bypass_cache: bool,
        c2: bool,
    ) -> AudioTransfer:
        if (
            self.source.sensitive
            and start <= 2 < start + count
            and self.source.rate > 8 * CD_RATE_KBPS
        ):
            raise DeviceError(DeviceErrorCode.READ_FAILED, "Read failed at this rate")
        block = super().read_audio(
            start, count, cancel, bypass_cache=bypass_cache, c2=c2
        )
        if (
            self.source.pcm_conflicts
            and start <= 2 < start + count
            and self.source.rate > 8 * CD_RATE_KBPS
        ):
            # Each independent read corrupts the same authored stereo frame to
            # a different value. The command and C2 map remain successful/clean.
            self.source.conflict_reads += 1
            data = bytearray(block.data)
            stride = 2646 if c2 else 2352
            offset = (2 - start) * stride + 400
            data[offset : offset + 4] = self.source.conflict_reads.to_bytes(4, "little")
            block = AudioTransfer(bytes(data), c2_pointers=c2, fresh=True)
        return AudioTransfer(block.data, c2_pointers=c2, fresh=self.source.fresh)
