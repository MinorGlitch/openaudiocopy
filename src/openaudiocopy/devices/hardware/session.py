"""Validate exclusive hardware reads against media lifetime and discovered layout."""

import math
import time
from collections.abc import Callable, Generator
from contextlib import contextmanager
from dataclasses import replace
from threading import Lock, get_ident

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import (
    DeviceError,
    DeviceErrorCode,
    ReadBlock,
    TrayLockSession,
)
from openaudiocopy.core.layout.edges import edge_regions
from openaudiocopy.core.layout.interfaces import InconclusiveLayout
from openaudiocopy.core.layout.intervals import playback_bounds
from openaudiocopy.core.layout.subchannel import QPosition
from openaudiocopy.core.models.disc import DiscLayout, DriveInfo
from openaudiocopy.core.models.drive_speed import DriveSpeed, validate_rate
from openaudiocopy.core.models.read_command import (
    DEFAULT_METHOD,
    AudioReading,
    ReadMethod,
)
from openaudiocopy.core.models.units import SectorAddress, SectorCount

from .acquisition import acquire, read_transfer, record_audio_result
from .audio import decode_audio, swap_channels
from .cache import (
    CachePlanner,
)
from .capabilities import CacheMethod, CacheRule
from .interfaces import (
    ByteOrder,
    EdgeFormConnection,
    HardwareConnection,
    MediaSnapshot,
    MetadataConnection,
    PositionConnection,
    ReadMethodConnection,
    SpeedConnection,
    SubchannelConnection,
)
from .mmc_metadata import cd_text_size, validate_catalog, validate_isrc, validate_track
from .read_commands import EdgeForms
from .read_history import ReadHistory


class HardwareSession:
    def __init__(
        self,
        connection: HardwareConnection,
        layout: DiscLayout,
        snapshot: MediaSnapshot,
        info: DriveInfo,
        cache_rule: CacheRule | None,
        clock: Callable[[], float] = time.perf_counter,
        *,
        eject: Callable[[CancellationToken], None] | None = None,
        selectable_speeds: tuple[int, ...] | None = None,
        reading: AudioReading | None = None,
    ) -> None:
        self._connection = connection
        self._audio_reading = reading or AudioReading()
        self._layout = layout
        self._snapshot = snapshot
        self._info = info
        self._cache_rule = cache_rule
        self._selectable_speeds = selectable_speeds
        self._cache_planner = CachePlanner()
        self._history: ReadHistory | None = None
        if cache_rule is not None and cache_rule.method == CacheMethod.DISPLACE:
            self._history = ReadHistory(cache_rule)
        self._clock = clock
        self._eject = eject
        self.read_seconds = 0.0
        self._sequence = 0
        self._reading = Lock()
        self._owner = get_ident()
        self.closed = False
        self._changed = False

    @property
    def layout(self) -> DiscLayout:
        return self._layout

    @property
    def read_method(self) -> ReadMethod:
        return self._audio_reading.method

    def edge_forms(self) -> EdgeForms:
        """The READ CD form the drive last answered before sector zero and
        past the lead-out, where the drive path tells."""
        if isinstance(self._connection, EdgeFormConnection):
            return self._connection.edge_forms()
        return EdgeForms()

    def use_lead_out_method(self, method: ReadMethod | None) -> None:
        """Read past the lead-out with this method, as Detect Read Features found."""
        self._audio_reading = replace(self._audio_reading, lead_out_method=method)

    def use_read_method(self, method: ReadMethod, cancel: CancellationToken) -> None:
        """Read audio with this method; the drive path may not offer it."""
        with self._read_guard():
            if isinstance(self._connection, ReadMethodConnection):
                self._connection.use_read_method(method, cancel)
            elif method != DEFAULT_METHOD:
                raise DeviceError(
                    DeviceErrorCode.UNSUPPORTED,
                    f"This drive path cannot read with Read command {method.label}",
                )
            self._audio_reading = replace(self._audio_reading, method=method)

    @property
    def subchannel_batch_size(self) -> int:
        return int(self._info.max_read_sectors)

    def set_tray_locked(self, locked: bool, cancel: CancellationToken) -> None:
        with self._read_guard():
            if locked:
                self.check_media(cancel)

            if not isinstance(self._connection, TrayLockSession):
                raise DeviceError(
                    DeviceErrorCode.UNSUPPORTED, "Drive tray locking is unavailable"
                )
            # Unlock the handle that acquired the lock even if media was removed.
            self._connection.set_tray_locked(locked, cancel)
            if locked:
                self.check_media(cancel)

    def eject(self, cancel: CancellationToken) -> None:
        with self._read_guard():
            self.check_media(cancel)
            if self._eject is None:
                raise DeviceError(
                    DeviceErrorCode.UNSUPPORTED, "Drive ejection is unavailable"
                )
            self._eject(cancel)

    def _metadata_read[T](
        self,
        operation: Callable[[MetadataConnection], T],
        cancel: CancellationToken,
    ) -> T:
        with self._read_guard():
            self.check_media(cancel)
            if not isinstance(self._connection, MetadataConnection):
                raise DeviceError(
                    DeviceErrorCode.UNSUPPORTED, "Disc metadata reading is unavailable"
                )
            try:
                value = operation(self._connection)
            except DeviceError as error:
                self._raise_read_error(error)
                raise
            self.check_media(cancel)
            return value

    def read_cd_text(self, cancel: CancellationToken) -> bytes:
        data = self._metadata_read(lambda source: source.read_cd_text(cancel), cancel)
        if not isinstance(data, bytes) or len(data) != cd_text_size(data[:4]):
            raise DeviceError(
                DeviceErrorCode.INVALID_RESPONSE, "Invalid CD-Text transfer"
            )
        return data

    def _speed_control[T](
        self, operation: Callable[[SpeedConnection], T], cancel: CancellationToken
    ) -> T:
        with self._read_guard():
            self.check_media(cancel)
            if not isinstance(self._connection, SpeedConnection):
                raise DeviceError(
                    DeviceErrorCode.UNSUPPORTED, "Drive speed control is unavailable"
                )
            try:
                result = operation(self._connection)
            except DeviceError as error:
                self._raise_read_error(error)
                raise
            self.check_media(cancel)
            return result

    def read_speed(self, cancel: CancellationToken) -> DriveSpeed:
        result = self._speed_control(lambda source: source.read_speed(cancel), cancel)
        if not isinstance(result, DriveSpeed):
            raise DeviceError(
                DeviceErrorCode.INVALID_RESPONSE, "Invalid drive speed result"
            )
        return result

    @property
    def selectable_read_speeds(self) -> tuple[int, ...] | None:
        return self._selectable_speeds

    def set_read_speed(self, kbps: int | None, cancel: CancellationToken) -> None:
        self._speed_control(
            lambda source: self._apply_speed(source, kbps, cancel), cancel
        )

    def _apply_speed(
        self, source: SpeedConnection, kbps: int | None, cancel: CancellationToken
    ) -> None:
        if kbps is not None:
            validate_rate(kbps)
        self._cache_planner.reset_timing()
        source.set_read_speed(kbps, cancel)

    def read_catalog(self, cancel: CancellationToken) -> str | None:
        return validate_catalog(
            self._metadata_read(lambda source: source.read_catalog(cancel), cancel)
        )

    def read_isrc(self, track_number: int, cancel: CancellationToken) -> str | None:
        cancel.check()
        validate_track(track_number)
        if not any(track.number == track_number for track in self.layout.tracks):
            raise DeviceError(
                DeviceErrorCode.OUT_OF_RANGE, "ISRC track is absent from the loaded TOC"
            )
        return validate_isrc(
            self._metadata_read(
                lambda source: source.read_isrc(track_number, cancel), cancel
            )
        )

    def read_position_samples(
        self,
        start: SectorAddress,
        end: SectorAddress,
        cancel: CancellationToken,
        *,
        play: bool,
    ) -> tuple[QPosition, ...]:
        with self._read_guard():
            cancel.check()
            if (
                type(start) is not int
                or type(end) is not int
                or not 0 < end - start <= 50
            ):
                raise DeviceError(
                    DeviceErrorCode.OUT_OF_RANGE, "Invalid position retrieval range"
                )
            if not any(
                (
                    0
                    if section.number == 1
                    else next(
                        t.start
                        for t in self.layout.tracks
                        if t.number == section.first_track
                    )
                )
                <= start
                < end
                <= section.lead_out
                for section in self.layout.sessions
            ):
                raise DeviceError(
                    DeviceErrorCode.OUT_OF_RANGE,
                    "Position retrieval crosses a session boundary",
                )
            self.check_media(cancel)
            if play:
                try:
                    lower, upper = playback_bounds(self.layout, start)
                except InconclusiveLayout as error:
                    raise DeviceError(
                        DeviceErrorCode.OUT_OF_RANGE, str(error)
                    ) from error
                if not lower <= start < end <= upper:
                    raise DeviceError(
                        DeviceErrorCode.OUT_OF_RANGE,
                        "Playback crosses a known audio boundary",
                    )
            if not isinstance(self._connection, PositionConnection):
                raise DeviceError(
                    DeviceErrorCode.UNSUPPORTED,
                    "Methods B and C are unavailable on this adapter",
                )
            try:
                samples = self._connection.position_samples(
                    start, end, cancel, play=play
                )
            except DeviceError as error:
                self._raise_read_error(error)
                raise
            self.check_media(cancel)
            if (
                not isinstance(samples, tuple)
                or not samples
                or len(samples) > 512
                or any(not isinstance(p, QPosition) for p in samples)
            ):
                raise DeviceError(
                    DeviceErrorCode.INVALID_RESPONSE,
                    "Invalid current-position observations",
                )
            return samples

    def check_media(self, cancel: CancellationToken) -> None:
        cancel.check()
        if self.closed:
            raise DeviceError(DeviceErrorCode.CLOSED, "The hardware session is closed")

        if self._changed:
            raise DeviceError(
                DeviceErrorCode.MEDIA_CHANGED, "Media changed during this session"
            )

        try:
            current = self._connection.media(cancel)
        except DeviceError as error:
            if error.code in (
                DeviceErrorCode.NO_MEDIA,
                DeviceErrorCode.DISCONNECTED,
                DeviceErrorCode.MEDIA_CHANGED,
            ):
                self._changed = True
                raise DeviceError(
                    DeviceErrorCode.MEDIA_CHANGED, "The loaded disc was removed"
                ) from error

            raise

        cancel.check()
        if current != self._snapshot:
            self._changed = True
            raise DeviceError(
                DeviceErrorCode.MEDIA_CHANGED, "The loaded disc has changed"
            )

    def read(
        self,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
        *,
        bypass_cache: bool = False,
        c2: bool = False,
    ) -> ReadBlock:
        with self._read_guard(audio=True):
            return self._read(start, count, cancel, bypass_cache=bypass_cache, c2=c2)

    @contextmanager
    def _read_guard(self, *, audio: bool = False) -> Generator[None]:
        if get_ident() != self._owner:
            raise DeviceError(
                DeviceErrorCode.BUSY, "A hardware session belongs to its opening thread"
            )

        if not self._reading.acquire(blocking=False):
            raise DeviceError(
                DeviceErrorCode.BUSY, "A read is already running in this session"
            )

        if not audio and self._history is not None:
            # Any other drive operation can move the pickup or change how the
            # drive buffers, so consecutive reading starts again after it.
            self._history.interrupted()

        try:
            yield
        except BaseException:
            # A command that was cancelled or rejected after the drive ran it
            # is not in the history, so what follows is no continuation.
            if self._history is not None:
                self._history.interrupted()
            raise
        finally:
            self._reading.release()

    @property
    def reads_subchannel(self) -> bool:
        """Whether this drive path can read raw subchannel at all."""
        return isinstance(self._connection, SubchannelConnection)

    def read_subchannel(
        self,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
    ) -> bytes:
        """Read addressed raw P-W within one session, including data sectors."""
        with self._read_guard():
            return self._read_subchannel(start, count, cancel)

    def _read_subchannel(
        self,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
    ) -> bytes:
        cancel.check()
        self._validate_size(start, count)
        # TOC data defines session lead-outs, but not the readable lead-in of a
        # later session. Session one also permits the bounded first-pregap probe.
        bounds = tuple(
            (
                -150
                if session.number == 1
                else next(
                    track.start
                    for track in self._layout.tracks
                    if track.number == session.first_track
                ),
                session.lead_out,
            )
            for session in self._layout.sessions
        )
        if not any(
            lower <= start and start + count <= upper for lower, upper in bounds
        ):
            raise DeviceError(
                DeviceErrorCode.OUT_OF_RANGE,
                "Subchannel read extends outside one known session",
            )

        self.check_media(cancel)
        if not isinstance(self._connection, SubchannelConnection):
            raise DeviceError(
                DeviceErrorCode.UNSUPPORTED,
                "Addressed subchannel reads are unavailable",
            )
        try:
            data = self._connection.read_subchannel(start, count, cancel)
        except DeviceError as error:
            self._raise_read_error(error)
            raise

        self.check_media(cancel)
        if not isinstance(data, bytes) or len(data) != count * 96:
            raise DeviceError(
                DeviceErrorCode.INVALID_RESPONSE,
                "Incomplete or invalid raw subchannel transfer",
            )
        return data

    def _validate_size(self, start: SectorAddress, count: SectorCount) -> None:
        if (
            type(start) is not int
            or type(count) is not int
            or not 0 < count <= self._info.max_read_sectors
        ):
            raise DeviceError(
                DeviceErrorCode.OUT_OF_RANGE, "Invalid hardware read size or address"
            )

    def read_edge(
        self,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
        *,
        bypass_cache: bool = False,
        c2: bool = False,
    ) -> ReadBlock:
        with self._read_guard(audio=True):
            return self._read(
                start, count, cancel, bypass_cache=bypass_cache, c2=c2, edge=True
            )

    def _raise_read_error(self, error: DeviceError) -> None:
        if error.code in (
            DeviceErrorCode.NO_MEDIA,
            DeviceErrorCode.DISCONNECTED,
            DeviceErrorCode.MEDIA_CHANGED,
        ):
            self._changed = True
            raise DeviceError(
                DeviceErrorCode.MEDIA_CHANGED, "Media changed during the read"
            ) from error

    def _read(
        self,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
        *,
        bypass_cache: bool,
        c2: bool,
        edge: bool = False,
    ) -> ReadBlock:
        cancel.check()
        info = self._info
        self._validate_audio_request(
            start, count, bypass_cache=bypass_cache, c2=c2, edge=edge
        )

        self.check_media(cancel)
        lead_out = self._lead_out_method(start, count, edge=edge)
        if lead_out is not None:
            return self._read_past_lead_out(
                lead_out, start, count, cancel, bypass_cache=bypass_cache, c2=c2
            )
        before = self._clock()
        try:
            if self._cache_rule is None:
                transfer = read_transfer(
                    self._connection,
                    start,
                    count,
                    cancel,
                    bypass_cache=bypass_cache,
                    c2=c2,
                    edge=edge,
                )
            else:
                transfer = acquire(
                    self._connection,
                    self._layout,
                    self._cache_rule,
                    start,
                    count,
                    cancel,
                    self.check_media,
                    bypass_cache=bypass_cache,
                    c2=c2,
                    edge=edge,
                    cache_planner=self._cache_planner,
                    history=self._history,
                    clock=self._clock,
                )
        except DeviceError as error:
            self._raise_read_error(error)
            raise
        elapsed = self._clock() - before
        if not math.isfinite(elapsed) or elapsed < 0:
            raise DeviceError(
                DeviceErrorCode.INVALID_RESPONSE, "Invalid native read timing"
            )
        self.check_media(cancel)
        if self._audio_reading.big_endian:
            transfer = replace(transfer, byte_order=ByteOrder.BIG)
        pcm, flags = decode_audio(transfer, count, c2=c2)
        if self._audio_reading.swap_channels:
            pcm, flags = swap_channels(pcm, flags)
        self.read_seconds = elapsed

        if transfer.fresh and not info.supports_fresh_reads:
            raise DeviceError(
                DeviceErrorCode.INVALID_RESPONSE,
                "Adapter reported a fresh read without supporting drive settings",
            )

        acquisition_id = None
        if transfer.fresh:
            self._sequence += 1
            acquisition_id = self._sequence

        return record_audio_result(
            ReadBlock(
                self._layout.media_id, start, pcm, acquisition_id, transfer.fresh, flags
            ),
            elapsed,
        )

    def _lead_out_method(
        self, start: SectorAddress, count: SectorCount, *, edge: bool
    ) -> ReadMethod | None:
        method = self._audio_reading.lead_out_method
        if not edge or method is None or method == self._audio_reading.method:
            return None
        if not isinstance(self._connection, ReadMethodConnection):
            return None
        return method if start + count > self._layout.lead_out else None

    def _read_past_lead_out(
        self,
        method: ReadMethod,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
        *,
        bypass_cache: bool,
        c2: bool,
    ) -> ReadBlock:
        """Read across the lead-out with its own method, then switch back."""
        assert isinstance(self._connection, ReadMethodConnection)
        reading = self._audio_reading
        self._connection.use_read_method(method, cancel)
        self._audio_reading = replace(reading, method=method, lead_out_method=None)
        try:
            return self._read(
                start, count, cancel, bypass_cache=bypass_cache, c2=c2, edge=True
            )
        finally:
            self._audio_reading = reading
            self._connection.use_read_method(reading.method, cancel)

    def _validate_audio_request(
        self,
        start: SectorAddress,
        count: SectorCount,
        *,
        bypass_cache: bool,
        c2: bool,
        edge: bool = False,
    ) -> None:
        info = self._info
        self._validate_size(start, count)

        if (c2 and not info.supports_c2) or (
            bypass_cache and not info.supports_cache_bypass
        ):
            raise DeviceError(
                DeviceErrorCode.UNSUPPORTED,
                "Requested drive read feature is unavailable",
            )

        regions = edge_regions(self._layout) if edge else self._layout.audio_regions()
        if not any(
            lower <= start and start + count <= upper for lower, upper in regions
        ):
            raise DeviceError(
                DeviceErrorCode.OUT_OF_RANGE, "Read extends outside known audio sectors"
            )
