"""A scripted OS connection, independent of virtual-drive recovery simulation."""

import random
from collections import Counter, OrderedDict
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from typing import Any

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode
from openaudiocopy.core.models.disc import DriveInfo
from openaudiocopy.core.models.units import SectorAddress, SectorCount
from openaudiocopy.devices.hardware.cache import CachePlanner, SectorRead
from openaudiocopy.devices.hardware.capabilities import (
    CacheMethod,
    CacheRule,
    HardwareIdentity,
)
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


@dataclass(frozen=True, slots=True)
class AudioRead:
    """One audio read command, as the connection received it."""

    start: SectorAddress
    count: SectorCount
    cancel: CancellationToken
    bypass_cache: bool
    c2: bool


type AnswerRead = Callable[[AudioRead], AudioTransfer]
type ReadSector = Callable[[int], bytes]


class ReadBehaviour:
    """One stackable effect on how a scripted drive answers audio reads.

    A backend applies its behaviours in order: the first sees each command
    first, and each sector request first on its way to the disc.
    """

    def answer(
        self, backend: ScriptedBackend, read: AudioRead, inner: AnswerRead
    ) -> AudioTransfer:
        return inner(read)

    def sector(
        self, backend: ScriptedBackend, position: int, inner: ReadSector
    ) -> bytes:
        return inner(position)

    def finish(
        self, backend: ScriptedBackend, read: AudioRead, transfer: AudioTransfer
    ) -> AudioTransfer:
        """Change the transfer after the backend's after_read hook has run."""
        return transfer


class CommandLog(ReadBehaviour):
    """Record the start and length of every audio command."""

    def __init__(self) -> None:
        self.commands: list[tuple[int, int]] = []

    def answer(
        self, backend: ScriptedBackend, read: AudioRead, inner: AnswerRead
    ) -> AudioTransfer:
        self.commands.append((read.start, read.count))
        return inner(read)


class UnreadableSectors(ReadBehaviour):
    """Fail every command that covers one of these sectors."""

    def __init__(self, code: DeviceErrorCode = DeviceErrorCode.READ_FAILED) -> None:
        self.sectors: set[int] = set()
        self.code = code

    def answer(
        self, backend: ScriptedBackend, read: AudioRead, inner: AnswerRead
    ) -> AudioTransfer:
        if not self.sectors.isdisjoint(range(read.start, read.start + read.count)):
            raise DeviceError(self.code, "Scripted displacement failure")
        return inner(read)


class FailAtCommand(ReadBehaviour):
    """Fail the n-th logged command, counting from one."""

    def __init__(self, code: DeviceErrorCode = DeviceErrorCode.READ_FAILED) -> None:
        self.command: int | None = None
        self.code = code

    def answer(
        self, backend: ScriptedBackend, read: AudioRead, inner: AnswerRead
    ) -> AudioTransfer:
        if len(backend.log) == self.command:
            raise DeviceError(self.code, "Scripted displacement failure")
        return inner(read)


class ShortTransfer(ReadBehaviour):
    """Return one byte too few for the n-th logged command."""

    def __init__(self) -> None:
        self.command: int | None = None

    def finish(
        self, backend: ScriptedBackend, read: AudioRead, transfer: AudioTransfer
    ) -> AudioTransfer:
        if len(backend.log) == self.command:
            return replace(transfer, data=transfer.data[:-1])
        return transfer


class SectorCache(ReadBehaviour):
    """A drive cache of whole sectors, with optional read-ahead.

    The native transport has no cache-control command and returns no C2, so
    reads through it neither bypass the cache nor request C2. A resident
    sector moves to the back of the eviction order when it is read, unless
    the cache evicts first in, first out.
    """

    def __init__(
        self, capacity: int = 3, read_ahead: int = 0, *, fifo: bool = False
    ) -> None:
        self.capacity = capacity
        self.read_ahead = read_ahead
        self.fifo = fifo
        self.resident: OrderedDict[int, bytes] = OrderedDict()
        self.physical_reads: Counter[int] = Counter()

    def answer(
        self, backend: ScriptedBackend, read: AudioRead, inner: AnswerRead
    ) -> AudioTransfer:
        assert not read.bypass_cache and not read.c2
        transfer = inner(read)
        end = read.start + read.count
        for position in range(
            end, min(len(backend.raw) // 2352, end + self.read_ahead)
        ):
            backend.sector(position)
        return transfer

    def sector(
        self, backend: ScriptedBackend, position: int, inner: ReadSector
    ) -> bytes:
        if position in self.resident:
            if not self.fifo:
                self.resident.move_to_end(position)
            return self.resident[position]
        self.physical_reads[position] += 1
        data = inner(position)
        if self.capacity:
            self.resident[position] = data
            while len(self.resident) > self.capacity:
                self.resident.popitem(last=False)
        return data


class StreamingCache(SectorCache):
    """A drive that holds the stretch it read last and reads on from there.

    A read inside that stretch comes from the cache, and while the drive
    answers it, it reads `reads_on` more sectors past the stretch's end. A read
    that goes on from the stretch extends it. Any other read seeks, and the
    drive then holds only what that read returned. The stretch keeps its
    latest `capacity` sectors.
    """

    def __init__(self, capacity: int, reads_on: int) -> None:
        super().__init__(capacity)
        self.reads_on = reads_on
        self.stretch: tuple[int, int] | None = None

    def answer(
        self, backend: ScriptedBackend, read: AudioRead, inner: AnswerRead
    ) -> AudioTransfer:
        assert not read.bypass_cache and not read.c2
        end = read.start + read.count
        stretch = self.stretch
        if stretch is None or not stretch[0] <= read.start <= stretch[1]:
            self.resident.clear()
            transfer = inner(read)
            self._hold(read.start, end)
            return transfer
        if end > stretch[1]:
            # Reading on from the stretch streams without a seek.
            transfer = inner(read)
            self._hold(stretch[0], end)
            return transfer

        transfer = inner(read)
        last = min(len(backend.raw) // 2352, stretch[1] + self.reads_on)
        for position in range(stretch[1], last):
            backend.sector(position)
        self._hold(stretch[0], last)
        return transfer

    def sector(
        self, backend: ScriptedBackend, position: int, inner: ReadSector
    ) -> bytes:
        if position not in self.resident:
            self.physical_reads[position] += 1
            self.resident[position] = inner(position)
        return self.resident[position]

    def _hold(self, start: int, end: int) -> None:
        start = max(start, end - self.capacity)
        for position in [item for item in self.resident if item < start]:
            del self.resident[position]
        self.stretch = (start, end)


class CorruptFirstRead(ReadBehaviour):
    """Flip one bit of a sector the first time the disc itself is read there."""

    def __init__(self) -> None:
        self.sectors: set[int] = set()

    def sector(
        self, backend: ScriptedBackend, position: int, inner: ReadSector
    ) -> bytes:
        data = inner(position)
        if position in self.sectors and backend.physical_reads[position] == 1:
            return bytes([data[0] ^ 0x80]) + data[1:]
        return data


class PacketLimit(ReadBehaviour):
    """Fail every logged command longer than the native packet limit."""

    def __init__(self, maximum: int) -> None:
        self.maximum = maximum

    def answer(
        self, backend: ScriptedBackend, read: AudioRead, inner: AnswerRead
    ) -> AudioTransfer:
        if read.count > self.maximum:
            raise DeviceError(DeviceErrorCode.READ_FAILED, "Native packet is too large")
        return inner(read)


def cached_reader_behaviours(
    capacity: int = 3,
    read_ahead: int = 0,
    *,
    fifo: bool = False,
    commands: Sequence[ReadBehaviour] = (),
) -> list[ReadBehaviour]:
    """The command faults and cache of a reader without cache control.

    Extra command behaviours see each command after it is logged.
    """
    return [
        CommandLog(),
        *commands,
        UnreadableSectors(),
        FailAtCommand(),
        ShortTransfer(),
        SectorCache(capacity, read_ahead, fifo=fifo),
        CorruptFirstRead(),
    ]


class ScriptedConnection[B: ScriptedBackend]:
    """Answer commands from the backend's scripted disc and behaviours."""

    def __init__(self, backend: B) -> None:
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
        read = AudioRead(start, count, cancel, bypass_cache, c2)
        transfer = self.backend.answer(read)
        self.backend.after_read()
        for behaviour in self.backend.behaviours:
            transfer = behaviour.finish(self.backend, read, transfer)
        if self.backend.transfer_override is not None:
            return self.backend.transfer_override

        return transfer

    def close(self) -> None:
        assert not self.closed
        self.closed = True


class ScriptedBackend:
    """A drive at the OS-connection boundary whose replies the test scripts.

    Subclasses that change how commands are answered name their connection
    type in connection_class instead of overriding connect.
    """

    connection_class: type[ScriptedConnection[Any]] = ScriptedConnection

    def __init__(self, *behaviours: ReadBehaviour) -> None:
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
        self.connections: list[ScriptedConnection[Any]] = []
        self.after_read: Callable[[], None] = lambda: None
        self.transfer_override: AudioTransfer | None = None
        self.error: DeviceErrorCode | None = None
        self.reads = 0
        self.identity: HardwareIdentity | None = None
        self.behaviours: list[ReadBehaviour] = list(behaviours)

    def discover(self, cancel: CancellationToken) -> tuple[DeviceListing, ...]:
        cancel.check()
        return (DeviceListing(self.info, True),)

    def connect(
        self, identifier: str, cancel: CancellationToken
    ) -> ScriptedConnection[Any]:
        cancel.check()
        if identifier != self.info.identifier:
            raise DeviceError(DeviceErrorCode.DISCONNECTED, "Disconnected")

        connection = self.connection_class(self)
        self.connections.append(connection)
        return connection

    def answer(self, read: AudioRead) -> AudioTransfer:
        """Answer a command through every behaviour, then from the disc."""

        def through(index: int, command: AudioRead) -> AudioTransfer:
            if index == len(self.behaviours):
                return self.read_disc(command)
            return self.behaviours[index].answer(
                self, command, lambda inner: through(index + 1, inner)
            )

        return through(0, read)

    def read_disc(self, read: AudioRead) -> AudioTransfer:
        data = b"".join(
            self.sector(position)
            for position in range(read.start, read.start + read.count)
        )
        if read.c2:
            data = b"".join(
                data[i : i + 2352] + bytes(294) for i in range(0, len(data), 2352)
            )
        return AudioTransfer(
            data, c2_pointers=read.c2, fresh=self.info.supports_fresh_reads
        )

    def sector(self, position: int) -> bytes:
        """Read one sector through every behaviour, then from the disc."""

        def through(index: int, sector: int) -> bytes:
            if index == len(self.behaviours):
                return self.raw[sector * 2352 : (sector + 1) * 2352]
            return self.behaviours[index].sector(
                self, sector, lambda inner: through(index + 1, inner)
            )

        return through(0, position)

    def behaviour[T: ReadBehaviour](self, kind: type[T]) -> T:
        for behaviour in self.behaviours:
            if isinstance(behaviour, kind):
                return behaviour
        raise LookupError(f"{type(self).__name__} has no {kind.__name__}")

    @property
    def log(self) -> list[tuple[int, int]]:
        return self.behaviour(CommandLog).commands

    @property
    def physical_reads(self) -> Counter[int]:
        return self.behaviour(SectorCache).physical_reads

    @property
    def cache(self) -> OrderedDict[int, bytes]:
        return self.behaviour(SectorCache).resident

    @property
    def capacity(self) -> int:
        return self.behaviour(SectorCache).capacity

    @capacity.setter
    def capacity(self, sectors: int) -> None:
        self.behaviour(SectorCache).capacity = sectors

    @property
    def read_ahead(self) -> int:
        return self.behaviour(SectorCache).read_ahead

    @read_ahead.setter
    def read_ahead(self, sectors: int) -> None:
        self.behaviour(SectorCache).read_ahead = sectors

    @property
    def corrupt_first(self) -> set[int]:
        return self.behaviour(CorruptFirstRead).sectors

    @property
    def unreadable(self) -> set[int]:
        return self.behaviour(UnreadableSectors).sectors

    @property
    def fail_at(self) -> int | None:
        return self.behaviour(FailAtCommand).command

    @fail_at.setter
    def fail_at(self, command: int | None) -> None:
        self.behaviour(FailAtCommand).command = command

    @property
    def fail_code(self) -> DeviceErrorCode:
        return self.behaviour(FailAtCommand).code

    @fail_code.setter
    def fail_code(self, code: DeviceErrorCode) -> None:
        # Unreadable sectors and the failing command report the same error.
        self.behaviour(FailAtCommand).code = code
        self.behaviour(UnreadableSectors).code = code

    @property
    def short_at(self) -> int | None:
        return self.behaviour(ShortTransfer).command

    @short_at.setter
    def short_at(self, command: int | None) -> None:
        self.behaviour(ShortTransfer).command = command

    def cache_rule(self, *, method: CacheMethod = CacheMethod.DISPLACE) -> CacheRule:
        if method == CacheMethod.UNCACHED:
            return CacheRule(method, max_read_sectors=self.info.max_read_sectors)
        return CacheRule(
            method,
            SectorCount(self.capacity),
            SectorCount(self.read_ahead),
            self.info.max_read_sectors,
        )


class CachedBackend(ScriptedBackend):
    """A 72-sector reader with a sector cache and no cache-control command."""

    def __init__(
        self,
        capacity: int = 3,
        read_ahead: int = 0,
        *,
        fifo: bool = False,
        commands: Sequence[ReadBehaviour] = (),
    ) -> None:
        super().__init__(
            *cached_reader_behaviours(
                capacity, read_ahead, fifo=fifo, commands=commands
            )
        )
        self.info = replace(
            self.info,
            supports_fresh_reads=False,
            supports_cache_bypass=False,
            supports_c2=False,
            max_read_sectors=SectorCount(8),
        )
        self.identity = HardwareIdentity(
            "Scripted reader", "1", "test-native-v1", "test-bus"
        )
        self.raw = b"".join(
            (((0x9E3779B9 * (i + 1)) ^ 0x5A5A5A5A) & 0xFFFFFFFF).to_bytes(4, "little")
            for i in range(72 * 588)
        )
        toc = bytearray(full_toc(((1, 0, False), (2, 24, False), (3, 48, False))))
        toc[34:37] = msf(72)  # A2's binary PMIN/PSEC/PFRAME.
        self.snapshot = MediaSnapshot("insertion-1", bytes(toc))


def cache_planner(
    *, readable: tuple[SectorRead, ...] = (), failed: tuple[SectorRead, ...] = ()
) -> CachePlanner:
    planner = CachePlanner()
    for window in readable:
        planner.completed(window, ())
    for read in failed:
        planner.failed(read)
    return planner


class DetectionConnection(ScriptedConnection):
    def __init__(self, backend: DetectionBackend) -> None:
        super().__init__(backend)
        self.detection_backend = backend

    def read_audio(
        self,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
        *,
        bypass_cache: bool,
        c2: bool,
    ) -> AudioTransfer:
        backend = self.detection_backend
        if c2 and not backend.c2_supported:
            raise DeviceError(DeviceErrorCode.UNSUPPORTED, "Fixture rejects C2")
        misses = [
            backend.physical_reads[position] for position in range(start, start + count)
        ]
        plain = super().read_audio(
            start, count, cancel, bypass_cache=bypass_cache, c2=False
        )
        fresh = any(
            backend.physical_reads[position] > before
            for position, before in zip(
                range(start, start + count), misses, strict=True
            )
        )
        seek = (
            backend.inner_seek_seconds if start < 2048 else backend.outer_seek_seconds
        )
        # Like a USB DVD writer that reread sectors near the lead-out which it
        # held in its cache.
        near = backend.slow_cached_near_lead_out
        lead_out = len(backend.raw) // 2352
        slow_cached = near > 0 and start + count > lead_out - near
        backend.elapsed += backend.command_seconds
        slow = fresh or backend.slow_cache or slow_cached
        backend.elapsed += seek if slow else 0.0003
        pcm = bytearray(plain.data)
        if backend.shift and count == 5 and len(backend.log) % 2:
            offset = start * 2352 + 4
            pcm[:] = backend.raw[offset : offset + count * 2352]
        if not c2:
            return AudioTransfer(bytes(pcm))
        flags = bytearray(count * 294)
        if backend.c2_fault != "clean" and count == 4:
            # An observed error not used to construct the plain-read reference.
            pcm[400] ^= 0xFF
            if backend.c2_fault == "reliable":
                flags[50] = 0x80
            elif backend.c2_fault == "all":
                flags[:] = b"\xff" * len(flags)
        data = b"".join(
            pcm[index * 2352 : (index + 1) * 2352]
            + flags[index * 294 : (index + 1) * 294]
            for index in range(count)
        )
        return AudioTransfer(data, c2_pointers=True)


class DetectionBackend(CachedBackend):
    connection_class = DetectionConnection

    def __init__(
        self, *, capacity: int = 3, read_ahead: int = 0, fifo: bool = False
    ) -> None:
        super().__init__(capacity, read_ahead, fifo=fifo)
        self.elapsed = 0.0
        self.c2_supported = True
        self.c2_fault = "clean"
        self.shift = False
        self.slow_cache = False
        # Cached reads this close to the lead-out take as long as disc reads.
        self.slow_cached_near_lead_out = 0
        self.command_seconds = 0.0
        self.inner_seek_seconds = 0.012
        self.outer_seek_seconds = 0.012
        self.raw = b"".join(
            ((i * 0x9E3779B9) & 0xFFFFFFFF).to_bytes(4, "little")
            for i in range(4096 * 588)
        )
        toc = bytearray(full_toc(((1, 0, False),)))
        toc[34:37] = msf(4096)
        self.snapshot = replace(self.snapshot, toc=bytes(toc))

    def clock(self) -> float:
        return self.elapsed
