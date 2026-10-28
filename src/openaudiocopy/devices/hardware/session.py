"""Validate exclusive hardware reads against media lifetime and discovered layout."""

import math
import time
from collections.abc import Callable, Generator
from contextlib import contextmanager
from threading import Lock, get_ident

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode, ReadBlock
from openaudiocopy.core.layout.contracts import InconclusiveLayout
from openaudiocopy.core.layout.intervals import playback_bounds
from openaudiocopy.core.layout.subchannel import QPosition
from openaudiocopy.core.models.disc import DiscLayout, DriveInfo
from openaudiocopy.core.models.units import SectorAddress, SectorCount

from .acquisition import acquire
from .audio import decode_audio
from .capabilities import CacheRule
from .contracts import (
    HardwareConnection,
    MediaSnapshot,
    MetadataConnection,
    PositionConnection,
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
    ) -> None:
        self._connection = connection
        self._layout = layout
        self._snapshot = snapshot
        self._info = info
        self._cache_rule = cache_rule
        self._clock = clock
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
        # later session. Only session one may reach back to disc-relative LBA 0.
        bounds = tuple(
            (
                0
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
    ) -> ReadBlock:
        cancel.check()
        info = self._info
        self._validate_size(start, count)

        if (c2 and not info.supports_c2) or (
            bypass_cache and not info.supports_cache_bypass
        ):
            raise DeviceError(
                DeviceErrorCode.UNSUPPORTED,
                "Requested drive read feature is unavailable",
            )

        if not any(
            lower <= start and start + count <= upper
            for lower, upper in self._layout.audio_regions()
        ):
            raise DeviceError(
                DeviceErrorCode.OUT_OF_RANGE, "Read extends outside known audio sectors"
            )

        self.check_media(cancel)
        before = self._clock()
        try:
            if self._cache_rule is None:
                transfer = self._connection.read_audio(
                    start, count, cancel, bypass_cache=bypass_cache, c2=c2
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
                )
        except DeviceError as error:
            self._raise_read_error(error)
            raise
        elapsed = self._clock() - before
        if not math.isfinite(elapsed) or elapsed < 0:
            raise DeviceError(
                DeviceErrorCode.INVALID_RESPONSE, "Invalid native read timing"
            )
        # A successful native call can still have raced removal or replacement.
        # Check again before allowing any payload into the extraction pipeline.
        self.check_media(cancel)
        pcm, flags = decode_audio(transfer, count, c2=c2)
        self.read_seconds = elapsed

        if transfer.fresh and not info.supports_fresh_reads:
            raise DeviceError(
                DeviceErrorCode.INVALID_RESPONSE,
                "Adapter supplied unsupported freshness evidence",
            )

        acquisition_id = None
        if transfer.fresh:
            self._sequence += 1
            acquisition_id = self._sequence

        return ReadBlock(
            self.layout.media_id, start, pcm, acquisition_id, transfer.fresh, flags
        )
