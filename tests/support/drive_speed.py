"""Native speed harnesses, speed jobs and spin-up readers."""

import ctypes
import struct
import time
import wave
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

from openaudiocopy.core.control import CancellationToken, ReadClock
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode, ReadBlock
from openaudiocopy.core.extraction.drive_control import DriveControl
from openaudiocopy.core.jobs.model import JobResult
from openaudiocopy.core.jobs.runner import ExtractionJob
from openaudiocopy.core.models.drive_speed import (
    CD_RATE_KBPS,
    DriveSpeed,
    SpeedReason,
    SpeedSettings,
)
from openaudiocopy.core.models.operation import ExtractionOperation
from openaudiocopy.core.models.output import OutputMode
from openaudiocopy.core.models.recovery import (
    RECOVERY_ROUND,
    ReadMode,
    ReadObservation,
    RecoveryQuality,
    SecureSettings,
)
from openaudiocopy.core.models.units import (
    FRAMES_PER_SECTOR,
    SECTOR_BYTES,
    SampleFramePosition,
    SampleRange,
    SectorAddress,
    SectorCount,
)
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.devices.hardware import HardwareService
from openaudiocopy.devices.hardware.interfaces import AudioTransfer
from openaudiocopy.devices.hardware.linux.native import SG_IO, SgRequest
from openaudiocopy.devices.hardware.windows.scsi import (
    SCSI_PASS_THROUGH,
    ScsiPassThrough,
)
from support.native_harness import LinuxHarness, WindowsHarness
from support.scripted_drive import ScriptedBackend, ScriptedConnection

# The observations describe two ordinary reads and High quality's five rounds.
ORDINARY_READS = 2
ROUNDS = 5
READ_LIMIT = ORDINARY_READS + ROUNDS * RECOVERY_ROUND

# A block that is reread, or a sector read on its own, leaves a round after
# this many reads of it have failed in a row.
UNREADABLE_READS = 3


def sectors(first: int, count: int) -> SampleRange:
    return SampleRange(
        SampleFramePosition(first * FRAMES_PER_SECTOR),
        SampleFramePosition((first + count) * FRAMES_PER_SECTOR),
    )


def clean(first: int, count: int = 20) -> ReadObservation:
    """The ordinary reads delivered the block."""
    return ReadObservation(
        source=sectors(first, count),
        attempt=ORDINARY_READS,
        limit=READ_LIMIT,
        rounds=0,
        read_errors=0,
        open_frames=0,
        settled=True,
        at_current_speed=True,
        sweep=False,
    )


def damaged(first: int, count: int = 20) -> ReadObservation:
    """The ordinary reads disagreed, so the block is about to be reread."""
    return ReadObservation(
        source=sectors(first, count),
        attempt=ORDINARY_READS,
        limit=READ_LIMIT,
        rounds=0,
        read_errors=0,
        open_frames=count * FRAMES_PER_SECTOR,
        settled=False,
        at_current_speed=True,
        sweep=False,
    )


def reread(
    first: int,
    count: int = 20,
    *,
    round_number: int,
    open_frames: int,
) -> ReadObservation:
    """One round ended with this many frames unconfirmed."""
    return ReadObservation(
        source=sectors(first, count),
        attempt=ORDINARY_READS + round_number * RECOVERY_ROUND,
        limit=READ_LIMIT,
        rounds=round_number,
        read_errors=0,
        open_frames=open_frames,
        settled=open_frames == 0 or round_number == ROUNDS,
        at_current_speed=True,
        sweep=False,
    )


class SpeedConnection(ScriptedConnection):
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
            and self.source.rate > self.source.readable_kbps
        ):
            raise DeviceError(DeviceErrorCode.READ_FAILED, "Read failed at this rate")
        block = super().read_audio(
            start, count, cancel, bypass_cache=bypass_cache, c2=c2
        )
        if (
            self.source.pcm_conflicts
            and start <= 2 < start + count
            and self.source.rate > self.source.readable_kbps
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


class SpeedBackend(ScriptedBackend):
    connection_class = SpeedConnection

    def __init__(self) -> None:
        super().__init__()
        self.rate = 24 * CD_RATE_KBPS
        self.requests: list[int | None] = []
        self.query_error: DeviceErrorCode | None = None
        self.set_error: DeviceErrorCode | None = None
        self.ignore = False
        # Commands that include sector 2 return it intact at or below this rate.
        self.readable_kbps = 8 * CD_RATE_KBPS
        self.sensitive = False
        self.pcm_conflicts = False
        self.conflict_reads = 0
        self.fresh = True
        self.after_speed: Callable[[], None] = lambda: None


def capabilities(current: int = 4224, maximum: int = 8448) -> bytes:
    # Include a block descriptor and unrelated page to verify page-relative fields.
    page = bytearray(24)
    page[0:2] = b"\x2a\x16"
    page[8:10] = maximum.to_bytes(2, "big")
    page[14:16] = current.to_bytes(2, "big")
    data = bytearray(8) + bytes(8) + b"\x01\x02\0\0" + page
    data[:2] = (len(data) - 2).to_bytes(2, "big")
    data[6:8] = (8).to_bytes(2, "big")
    return bytes(data)


def assert_query(cdb: bytes, size: int) -> None:
    assert (
        cdb == bytes.fromhex("5a 08 2a 00 00 00 00") + size.to_bytes(2, "big") + b"\0"
    )


class LinuxSpeedHarness(LinuxHarness):
    def __init__(self) -> None:
        super().__init__()
        self.rate = 4224
        self.speed_requests: list[int] = []

    def ioctl(self, fd: int, code: int, argument: int | bytearray) -> int:
        if code == SG_IO:
            assert isinstance(argument, bytearray)
            request = SgRequest.from_buffer(argument)
            cdb = ctypes.string_at(request.command, request.command_length)
            if cdb[0] == 0x5A:
                assert_query(cdb, request.data_length)
                data = capabilities(self.rate)[: request.data_length]
                ctypes.memmove(request.data, data, len(data))
                request.residual = request.data_length - len(data)
                return 0
            if cdb[0] == 0xBB:
                assert request.data_length == 0
                self.rate = int.from_bytes(cdb[2:4], "big")
                assert cdb == b"\xbb\0" + cdb[2:4] + b"\xff\xff" + bytes(6)
                self.speed_requests.append(self.rate)
                return 0
        return super().ioctl(fd, code, argument)


class WindowsSpeedHarness(WindowsHarness):
    def __init__(self) -> None:
        super().__init__()
        self.rate = 4224
        self.speed_requests: list[int] = []
        self.deny_query = False

    def open_commands(self, _path: str) -> int:
        if self.deny_query:
            raise DeviceError(
                DeviceErrorCode.PERMISSION_DENIED, "Command access denied"
            )
        return 43

    def control(
        self,
        handle: int,
        command: int,
        payload: bytes,
        capacity: int,
        *,
        alignment: int = 1,
    ) -> bytes:
        if command == 0x24060:
            assert handle == 42 and capacity == 0 and len(payload) == 12
            request_type, self.rate, write_rate, rotation = struct.unpack(
                "<IHHI", payload
            )
            assert (request_type, write_rate, rotation) == (0, 65535, 0)
            self.speed_requests.append(self.rate)
            return b""
        if command == SCSI_PASS_THROUGH:
            assert handle == 43
            data = bytearray(payload)
            request = ScsiPassThrough.from_buffer(data)
            cdb = bytes(request.command[: request.command_length])
            assert_query(cdb, request.data_length)
            assert request.direction == 1 and request.data_offset % alignment == 0
            body = capabilities(self.rate)[: request.data_length]
            data[request.data_offset : request.data_offset + len(body)] = body
            request.sense_length = 0
            return bytes(data[: request.data_offset + len(body)])
        return super().control(handle, command, payload, capacity, alignment=alignment)


# The fixture drive transfers four sectors per command. Two of them repeat the
# end of the preceding block, so a four-sector track is two blocks and the
# command for sectors 2-3 also returns sectors 0-1.
TRACK_BYTES = 4 * SECTOR_BYTES


def job(
    backend: SpeedBackend,
    destination: Path,
    settings: SpeedSettings,
    *,
    mode: OutputMode = OutputMode.TRACKS,
    token: CancellationToken | None = None,
    quality: RecoveryQuality = RecoveryQuality.LOW,
    read_mode: ReadMode = ReadMode.SECURE,
    use_c2: bool = True,
) -> ExtractionJob:
    token = token or CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, token)
    drive = drive.with_declared_features(
        SecureSettings(align_reads=False, use_c2=use_c2)
    )
    drive = drive.with_layout(
        replace(
            drive.layout,
            tracks=tuple(
                replace(t, pregap_known=True, indices_complete=True)
                for t in drive.layout.tracks
            ),
        )
    )
    plan = make_plan(
        drive.info,
        drive.layout,
        [1, 2],
        {},
        destination,
        ExtractionSettings(
            use_accuraterip=False,
            read_mode=read_mode,
            secure=SecureSettings(align_reads=False, use_c2=use_c2, quality=quality),
            speed=settings,
        ),
        operation=ExtractionOperation.TEST_COPY,
        output_mode=mode,
    )
    return ExtractionJob(plan, drive, token)


def track_audio(result: JobResult, number: int) -> bytes:
    with wave.open(str(result.tracks[number - 1].output), "rb") as stream:
        return stream.readframes(stream.getnframes())


def recovery_requests(result: JobResult) -> list[int | None]:
    return [
        change.requested_kbps
        for change in result.drive_control.changes
        if change.reason == SpeedReason.RECOVERY
    ]


class SimulatedTimeToken(CancellationToken):
    """Advance a simulated clock by each wait; optionally cancel while waiting."""

    def __init__(self, *, cancel_wait: bool = False) -> None:
        super().__init__()
        self.now = 0.0
        self.cancel_wait = cancel_wait

    def wait(self, seconds: float) -> None:
        self.now += seconds
        if self.cancel_wait:
            self.cancel()
        self.check()


class FastForwardClock(ReadClock):
    """Real elapsed time, with scheduled pauses skipped instead of slept."""

    def __init__(self) -> None:
        self.skipped = 0.0
        super().__init__(lambda: time.monotonic() + self.skipped)

    def pause(self, seconds: float, cancel: CancellationToken) -> None:
        cancel.check()
        self.skipped += seconds


class ScratchReader:
    def __init__(self, *, fault: str = "") -> None:
        backend = SpeedBackend()
        drive = HardwareService(backend).load(
            backend.info.identifier, CancellationToken()
        )
        self.layout = drive.layout
        self.requests: list[tuple[int, int]] = []
        self.fault = fault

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
        assert not bypass_cache and not c2
        if self.fault in ("read", "media"):
            code = DeviceErrorCode.READ_FAILED
            if self.fault == "media":
                code = DeviceErrorCode.MEDIA_CHANGED
            raise DeviceError(code, "Scripted spin-up failure")
        block = ReadBlock(
            self.layout.media_id, start, b"\x12\x34\x56\x78" * (588 * count)
        )
        if self.fault == "address":
            return replace(block, start=SectorAddress(start + 1))
        if self.fault == "short":
            return replace(block, pcm=block.pcm[:-4])
        return block


def warm_up(
    reader: ScratchReader, token: SimulatedTimeToken, warnings: list[str]
) -> DriveControl:
    control = DriveControl(
        reader,
        SpeedSettings(spin_up=True),
        warnings.append,
        clock=ReadClock(lambda: token.now),
    )
    control.warm_up(
        reader, SectorAddress(1), SectorCount(3), token, end=SectorAddress(8)
    )
    return control
