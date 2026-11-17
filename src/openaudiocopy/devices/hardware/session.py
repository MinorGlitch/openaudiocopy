"""Validate exclusive hardware reads against media lifetime and discovered layout."""

import math
import time
from collections.abc import Callable, Generator
from contextlib import contextmanager
from threading import Lock, get_ident

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import (
    DeviceError,
    DeviceErrorCode,
    ReadBlock,
    ReadRequest,
    TrayLockSession,
    validate_read_group,
)
from openaudiocopy.core.layout.edges import edge_regions
from openaudiocopy.core.layout.interfaces import InconclusiveLayout
from openaudiocopy.core.layout.intervals import playback_bounds
from openaudiocopy.core.layout.subchannel import QPosition
from openaudiocopy.core.models.disc import DiscLayout, DriveInfo
from openaudiocopy.core.models.drive_speed import DriveSpeed, validate_rate
from openaudiocopy.core.models.units import SectorAddress, SectorCount

from .acquisition import acquire, displace, read_transfer, record_audio_result
from .audio import decode_audio
from .cache import (
    CachePlanner,
    SectorRead,
)
from .capabilities import CacheMethod, CacheRule
from .interfaces import (
    HardwareConnection,
    MediaSnapshot,
    MetadataConnection,
    PositionConnection,
    SpeedConnection,
    SubchannelConnection,
)
from .mmc_metadata import cd_text_size, validate_catalog, validate_isrc, validate_track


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
    ) -> None:
        self._connection = connection
        self._layout = layout
        self._snapshot = snapshot
        self._info = info
        self._cache_rule = cache_rule
        self._cache_planner = CachePlanner()
        self._cache_speed_ready = cache_rule is None or not cache_rule.tested_speeds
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
    def allowed_read_speeds(self) -> tuple[int | None, ...] | None:
        return self._cache_rule.tested_speeds if self._cache_rule is not None else None

    def set_read_speed(self, kbps: int | None, cancel: CancellationToken) -> None:
        self._speed_control(
            lambda source: self._apply_speed(source, kbps, cancel), cancel
        )

    def _apply_speed(
        self, source: SpeedConnection, kbps: int | None, cancel: CancellationToken
    ) -> None:
        if kbps is not None:
            validate_rate(kbps)
        allowed = self.allowed_read_speeds
        if allowed and kbps not in allowed:
            raise DeviceError(
                DeviceErrorCode.OUT_OF_RANGE,
                "This read speed was not tested with the saved cache settings. "
                "Run Detect Read Features or choose a tested speed.",
            )

        previously_ready = self._cache_speed_ready
        self._cache_speed_ready = False
        self._cache_planner.reset_timing()
        try:
            source.set_read_speed(kbps, cancel)
        except DeviceError as error:
            if error.code == DeviceErrorCode.UNSUPPORTED:
                self._cache_speed_ready = previously_ready
            raise
        if allowed == ():
            raise DeviceError(
                DeviceErrorCode.OUT_OF_RANGE,
                "Saved cache tests cover only the unchanged read speed. "
                "Run Detect Read Features before changing speed.",
            )
        if allowed is not None and kbps is not None:
            try:
                reported = source.read_speed(cancel)
            except DeviceError as error:
                if error.code in (
                    DeviceErrorCode.MEDIA_CHANGED,
                    DeviceErrorCode.NO_MEDIA,
                    DeviceErrorCode.DISCONNECTED,
                ):
                    raise
                raise DeviceError(
                    DeviceErrorCode.OUT_OF_RANGE,
                    "The cache-tested read speed could not be confirmed.",
                ) from error
            if reported.current_kbps != kbps:
                raise DeviceError(
                    DeviceErrorCode.OUT_OF_RANGE,
                    "The drive did not confirm a cache-tested read speed.",
                )
        self._cache_speed_ready = True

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
        with self._read_guard():
            return self._read(start, count, cancel, bypass_cache=bypass_cache, c2=c2)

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
        with self._read_guard():
            for request in requests:
                self._validate_audio_request(
                    request.start, request.count, bypass_cache=bypass_cache, c2=c2
                )
            self.check_media(cancel)
            self._prepare_cache_speed(bypass_cache, cancel)
            rule = self._cache_rule
            fresh = rule is not None and rule.method == CacheMethod.UNCACHED
            acquisition_id = None
            protected = SectorRead(
                requests[0].start,
                SectorCount(
                    requests[-1].start + requests[-1].count - requests[0].start
                ),
            )
            if bypass_cache and rule is not None:
                try:
                    self._cache_planner.plan(
                        self._layout,
                        protected,
                        rule,
                        self._connection.info.max_read_sectors,
                    )
                except DeviceError as error:
                    if error.code != DeviceErrorCode.UNSUPPORTED:
                        raise
                    # A short audio region can fit individual displacement
                    # windows even when no window lies outside the whole group.
                    # Planning issued no commands and consumed no attempt.
                    for index, request in enumerate(requests):
                        cancel.check()
                        before_read(index)
                        received(
                            index,
                            self._read(
                                request.start,
                                request.count,
                                cancel,
                                bypass_cache=bypass_cache,
                                c2=c2,
                            ),
                        )
                    cancel.check()
                    return

            try:
                for index, request in enumerate(requests):
                    cancel.check()
                    before_read(index)
                    before = self._clock()
                    if index == 0 and bypass_cache and rule is not None:
                        displace(
                            self._connection,
                            self._layout,
                            rule,
                            protected,
                            cancel,
                            self.check_media,
                            cache_planner=self._cache_planner,
                            clock=self._clock,
                        )
                        fresh = True

                    self.check_media(cancel)
                    transfer = read_transfer(
                        self._connection,
                        request.start,
                        request.count,
                        cancel,
                        bypass_cache=bypass_cache if rule is None else False,
                        c2=c2,
                        edge=False,
                    )
                    self.check_media(cancel)
                    pcm, flags = decode_audio(transfer, request.count, c2=c2)
                    elapsed = self._clock() - before
                    if not math.isfinite(elapsed) or elapsed < 0:
                        raise DeviceError(
                            DeviceErrorCode.INVALID_RESPONSE,
                            "Invalid native read timing",
                        )
                    self.read_seconds = elapsed
                    current_fresh = fresh or (rule is None and transfer.fresh)
                    if current_fresh and not self._info.supports_fresh_reads:
                        raise DeviceError(
                            DeviceErrorCode.INVALID_RESPONSE,
                            "Adapter reported an unsupported fresh acquisition",
                        )
                    if current_fresh and acquisition_id is None:
                        self._sequence += 1
                        acquisition_id = self._sequence
                    received(
                        index,
                        record_audio_result(
                            ReadBlock(
                                self._layout.media_id,
                                request.start,
                                pcm,
                                acquisition_id if current_fresh else None,
                                current_fresh,
                                flags,
                            ),
                            elapsed,
                        ),
                    )
            except DeviceError as error:
                self._raise_read_error(error)
                raise
            cancel.check()

    @contextmanager
    def _read_guard(self) -> Generator[None]:
        if get_ident() != self._owner:
            raise DeviceError(
                DeviceErrorCode.BUSY, "A hardware session belongs to its opening thread"
            )

        if not self._reading.acquire(blocking=False):
            raise DeviceError(
                DeviceErrorCode.BUSY, "A read is already running in this session"
            )

        try:
            yield
        finally:
            self._reading.release()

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
        with self._read_guard():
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
                self._prepare_cache_speed(bypass_cache, cancel)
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
        pcm, flags = decode_audio(transfer, count, c2=c2)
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

    def _prepare_cache_speed(
        self, bypass_cache: bool, cancel: CancellationToken
    ) -> None:
        rule = self._cache_rule
        if rule is None or self._cache_speed_ready:
            return
        if not bypass_cache and rule.method != CacheMethod.UNCACHED:
            return
        allowed = rule.tested_speeds
        if (
            allowed
            and None in allowed
            and isinstance(self._connection, SpeedConnection)
        ):
            self._apply_speed(self._connection, None, cancel)
            self.check_media(cancel)
            return
        raise DeviceError(
            DeviceErrorCode.OUT_OF_RANGE,
            "A cache-tested read speed must be selected before secure reading.",
        )
