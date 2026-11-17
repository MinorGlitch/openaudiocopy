"""Deterministic audio device with exclusive sessions and scripted read failures."""

import struct
from collections.abc import Callable, Generator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from enum import StrEnum
from threading import Lock
from typing import Protocol

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import (
    DeviceError,
    DeviceErrorCode,
    ReadBlock,
    ReadRequest,
    ReadSession,
    validate_read_group,
)
from openaudiocopy.core.models.disc import DiscLayout, DiscTrack, DriveInfo
from openaudiocopy.core.models.units import (
    FRAME_BYTES,
    FRAMES_PER_SECTOR,
    SECTOR_BYTES,
    SampleFrameCount,
    SampleFramePosition,
    SectorAddress,
    SectorCount,
    sector_frames,
    sector_position,
)

from .sample_slips import SampleSlip, apply_slips


class PcmSource(Protocol):
    def read(self, start: SampleFramePosition, count: SampleFrameCount) -> bytes: ...


@dataclass(frozen=True, slots=True)
class MemoryPcm:
    """Literal source bytes, useful for independent fixtures and small images."""

    pcm: bytes
    origin: SampleFramePosition = SampleFramePosition(0)

    def __post_init__(self) -> None:
        if len(self.pcm) % FRAME_BYTES:
            raise ValueError("Source must contain complete stereo sample frames")

    def read(self, start: SampleFramePosition, count: SampleFrameCount) -> bytes:
        offset = start - self.origin
        if offset < 0 or count < 0:
            raise ValueError("Read precedes the memory source or has a negative count")

        return self.pcm[offset * FRAME_BYTES : (offset + count) * FRAME_BYTES]


class GeneratedPcm:
    """A quiet periodic stereo ramp, generated without holding a disc in RAM."""

    def __init__(self) -> None:
        self._cycle = b"".join(
            struct.pack("<hh", frame - 2048, 2047 - frame) for frame in range(4096)
        )

    def read(self, start: SampleFramePosition, count: SampleFrameCount) -> bytes:
        if count < 0:
            raise ValueError("Generated source count must be nonnegative")

        offset = start * FRAME_BYTES % len(self._cycle)
        length = count * FRAME_BYTES
        repeats = (offset + length + len(self._cycle) - 1) // len(self._cycle)

        return (self._cycle * repeats)[offset : offset + length]


class FaultKind(StrEnum):
    READ_ERROR = "read_error"
    SHORT_READ = "short_read"
    MEDIA_CHANGE = "media_change"
    CORRUPT = "corrupt"
    SHIFT = "shift"
    C2_ERROR = "c2_error"
    CACHED = "cached"
    SAMPLE_SLIP = "sample_slip"


@dataclass(frozen=True, slots=True)
class ReadFault:
    """Command-relative faults; disc_relative pins their positions to the audio."""

    call: int
    kind: FaultKind
    shift_frames: int = 0
    corrupt_frames: tuple[int, ...] = ()
    c2_masks: tuple[tuple[int, int], ...] = ()
    disc_relative: bool = False
    sample_slips: tuple[SampleSlip, ...] = ()

    def __post_init__(self) -> None:
        if self.call < 1:
            raise ValueError("Read ordinals start at one")

        if any(frame < 0 for frame in self.corrupt_frames) or any(
            frame < 0 or not 0 < mask < 16 for frame, mask in self.c2_masks
        ):
            raise ValueError("Fault frame indices must be nonnegative")


class VirtualDrive:
    def with_layout(self, layout: DiscLayout) -> VirtualDrive:
        from copy import copy
        from dataclasses import replace

        if (
            len(layout.tracks) != len(self.layout.tracks)
            or replace(
                layout,
                tracks=tuple(
                    replace(new, emphasis=old.emphasis)
                    for new, old in zip(layout.tracks, self.layout.tracks, strict=True)
                ),
            )
            != self.layout
        ):
            raise ValueError("The virtual disc geometry changed")
        drive = copy(self)
        drive._layout = layout
        return drive

    def __init__(
        self,
        layout: DiscLayout,
        source: PcmSource,
        *,
        identifier: str = "virtual-audio",
        faults: tuple[ReadFault, ...] = (),
        read_latency: float = 0,
        caches_audio: bool = False,
        supports_cache_bypass: bool = True,
        supports_c2: bool = True,
    ) -> None:
        if read_latency < 0:
            raise ValueError("This virtual drive requires nonnegative latency")

        if len({fault.call for fault in faults}) != len(faults):
            raise ValueError("Only one scripted fault is allowed per read")

        self._layout = layout
        self._info = DriveInfo(
            identifier,
            "Virtual audio disc",
            True,
            supports_c2=supports_c2,
            supports_cache_bypass=supports_cache_bypass,
            supports_fresh_reads=True,
        )

        self._source = source
        self._faults = {fault.call: fault for fault in faults}
        self._caches_audio = caches_audio
        self._latency = read_latency
        self._lock = Lock()

    @property
    def info(self) -> DriveInfo:
        return self._info

    @property
    def layout(self) -> DiscLayout:
        return self._layout

    @contextmanager
    def open(
        self, media_id: str, *, cancel: CancellationToken | None = None
    ) -> Generator[ReadSession]:
        if cancel is not None:
            cancel.check()

        if not self._lock.acquire(blocking=False):
            raise DeviceError(
                DeviceErrorCode.BUSY, "Drive already has an active session"
            )

        try:
            if media_id != self.layout.media_id:
                raise DeviceError(
                    DeviceErrorCode.MEDIA_CHANGED, "Disc identity has changed"
                )

            session = _VirtualSession(self)

            try:
                yield session
            finally:
                session.closed = True
        finally:
            self._lock.release()


class _VirtualSession:
    def __init__(self, drive: VirtualDrive) -> None:
        self.drive = drive
        self.calls = 0
        self.closed = False
        self._changed = False
        self._cache: tuple[SectorAddress, SectorCount, ReadBlock] | None = None
        self._acquisition = 0

    @property
    def layout(self) -> DiscLayout:
        return self.drive.layout

    @property
    def group_read_limit(self) -> int:
        return 8

    def read_group(
        self,
        requests: tuple[ReadRequest, ...],
        cancel: CancellationToken,
        *,
        before_read: Callable[[int], None],
        received: Callable[[int, ReadBlock], None],
        bypass_cache: bool = False,
        c2: bool = False,
    ) -> None:
        validate_read_group(requests)
        # Use the same fault and cache implementation as individual commands.
        # Group membership never grants freshness to a simulated cached return.
        for index, request in enumerate(requests):
            cancel.check()
            before_read(index)
            block = self.read(
                request.start,
                request.count,
                cancel,
                bypass_cache=bypass_cache,
                c2=c2,
            )
            received(index, block)

    def read(
        self,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
        *,
        bypass_cache: bool = False,
        c2: bool = False,
    ) -> ReadBlock:
        cancel.check()

        if self.closed:
            raise DeviceError(DeviceErrorCode.READ_FAILED, "Device session is closed")

        if self._changed:
            raise DeviceError(
                DeviceErrorCode.MEDIA_CHANGED, "Virtual media was removed"
            )

        if (bypass_cache and not self.drive.info.supports_cache_bypass) or (
            c2 and not self.drive.info.supports_c2
        ):
            raise DeviceError(
                DeviceErrorCode.UNSUPPORTED, "Requested read feature is unavailable"
            )

        if count <= 0 or count > self.drive.info.max_read_sectors:
            raise DeviceError(
                DeviceErrorCode.OUT_OF_RANGE, "Read exceeds the device limit"
            )

        if not any(
            lower <= start and start + count <= upper
            for lower, upper in self.layout.audio_regions()
        ):
            raise DeviceError(
                DeviceErrorCode.OUT_OF_RANGE, "Read is outside known audio sectors"
            )

        cancel.wait(self.drive._latency)
        self.calls += 1
        fault = self.drive._faults.get(self.calls)
        kind = fault.kind if fault is not None else None
        if kind == FaultKind.READ_ERROR:
            raise DeviceError(
                DeviceErrorCode.READ_FAILED, "Scripted virtual read error"
            )

        if kind == FaultKind.MEDIA_CHANGE:
            self._changed = True
            raise DeviceError(
                DeviceErrorCode.MEDIA_CHANGED, "Scripted virtual media removal"
            )

        if (
            self._cache is not None
            and self._cache[:2] == (start, count)
            and (
                (self.drive._caches_audio and not bypass_cache)
                or kind == FaultKind.CACHED
            )
        ):
            previous = self._cache[2]
            return replace(
                previous, fresh=False, c2_masks=previous.c2_masks if c2 else None
            )

        shift = fault.shift_frames if fault is not None else 0
        source_start = sector_position(start) + shift
        slips = tuple(
            replace(slip, word=slip.word - source_start * 2)
            if fault is not None and fault.disc_relative
            else slip
            for slip in (fault.sample_slips if fault is not None else ())
            if fault is None
            or not fault.disc_relative
            or source_start * 2 <= slip.word < (source_start + sector_frames(count)) * 2
        )
        extra = (sum(slip.remove for slip in slips) + 1) // 2
        if slips and source_start + sector_frames(count) + extra > sector_position(
            self.layout.lead_out
        ):
            raise DeviceError(
                DeviceErrorCode.READ_FAILED, "Sample slip needs audio past the disc end"
            )

        try:
            pcm = self.drive._source.read(
                SampleFramePosition(source_start),
                SampleFrameCount(sector_frames(count) + extra),
            )
        except ValueError as error:
            raise DeviceError(DeviceErrorCode.READ_FAILED, str(error)) from error

        if kind == FaultKind.SHORT_READ:
            pcm = pcm[: max(0, len(pcm) - SECTOR_BYTES)]

        corrupted = fault.corrupt_frames if fault is not None else ()

        if kind == FaultKind.CORRUPT and not corrupted:
            corrupted = (0,)

        if corrupted:
            changed = bytearray(pcm)

            for position in corrupted:
                frame = (
                    position - (sector_position(start) + shift)
                    if fault and fault.disc_relative
                    else position
                )

                if 0 <= frame * FRAME_BYTES < len(changed):
                    changed[frame * FRAME_BYTES] ^= 1

            pcm = bytes(changed)

        flags = bytearray(len(pcm) // FRAME_BYTES)
        marked = fault.c2_masks if fault is not None else ()

        if kind == FaultKind.C2_ERROR and not marked:
            marked = ((0, 0xF),)

        for position, mask in marked:
            frame = (
                position - (sector_position(start) + shift)
                if fault and fault.disc_relative
                else position
            )

            if 0 <= frame < len(flags):
                flags[frame] |= mask

        if slips:
            try:
                pcm, flags = apply_slips(pcm, bytes(flags), slips, sector_frames(count))
            except ValueError as error:
                raise DeviceError(DeviceErrorCode.READ_FAILED, str(error)) from error

        self._acquisition += 1
        block = ReadBlock(
            self.layout.media_id, start, pcm, self._acquisition, True, bytes(flags)
        )

        if self._cache is not None and (
            (self.drive._caches_audio and not bypass_cache) or kind == FaultKind.CACHED
        ):
            previous = self._cache[2]
            origin, old_origin = (
                start * FRAMES_PER_SECTOR,
                previous.start * FRAMES_PER_SECTOR,
            )
            begin = max(origin, old_origin)
            end = min(
                origin + len(pcm) // FRAME_BYTES,
                old_origin + len(previous.pcm) // FRAME_BYTES,
            )

            if begin < end:
                # A changed command can still reuse cached overlapping audio.
                # Mixed old/new responses cannot claim a fresh acquisition.
                output = bytearray(pcm)
                old_first, old_last = begin - old_origin, end - old_origin
                first, last = begin - origin, end - origin
                output[first * FRAME_BYTES : last * FRAME_BYTES] = previous.pcm[
                    old_first * FRAME_BYTES : old_last * FRAME_BYTES
                ]

                assert previous.c2_masks is not None

                flags[first:last] = previous.c2_masks[old_first:old_last]
                block = replace(
                    block, pcm=bytes(output), c2_masks=bytes(flags), fresh=False
                )

        self._cache = start, count, block
        cancel.check()
        return block if c2 else replace(block, c2_masks=None)


def demonstration_drive(
    *,
    read_latency: float = 0.01,
    faults: tuple[ReadFault, ...] = (),
) -> VirtualDrive:
    """Three ten-second audio tracks. No recorded CD or network is involved."""
    tracks = tuple(
        DiscTrack(
            number, SectorAddress((number - 1) * 750), SectorAddress(number * 750)
        )
        for number in range(1, 4)
    )
    layout = DiscLayout("synthetic-stereo-ramp-v1", tracks, SectorAddress(2250))
    return VirtualDrive(
        layout, GeneratedPcm(), read_latency=read_latency, faults=faults
    )
