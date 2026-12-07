"""Exclusive hardware sessions, media checks and validated sector reads."""

import time
from collections.abc import Callable, Generator
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass, replace
from threading import Lock

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import (
    DeviceError,
    DeviceErrorCode,
    ReadSession,
)
from openaudiocopy.core.models.disc import DiscLayout, DriveInfo
from openaudiocopy.core.models.read_command import DEFAULT_METHOD, AudioReading
from openaudiocopy.core.models.recovery import SecureSettings

from .capabilities import CacheRule, HardwareIdentity, configured_info
from .interfaces import HardwareBackend, HardwareConnection, MediaSnapshot, TrayBackend
from .session import HardwareSession


@dataclass(frozen=True, slots=True)
class HardwareDrive:
    info: DriveInfo
    layout: DiscLayout
    _snapshot: MediaSnapshot
    _backend: HardwareBackend
    _lock: Lock
    _native_info: DriveInfo
    identity: HardwareIdentity | None
    _cache_rule: CacheRule | None = None
    # The read rates feature detection found this drive can be set to.
    _selectable_speeds: tuple[int, ...] | None = None
    secure_settings: SecureSettings | None = None
    declared_features: SecureSettings | None = None
    # The read command and sample layout chosen or detected for this drive.
    audio_reading: AudioReading = AudioReading()
    # EAC's CD-Text Read capable drive: whether CD-Text is read from it.
    reads_cd_text: bool = True

    @property
    def insertion_generation(self) -> str:
        return self._snapshot.generation

    def eject(self, cancel: CancellationToken) -> None:
        cancel.check()
        if not isinstance(self._backend, TrayBackend):
            raise DeviceError(
                DeviceErrorCode.UNSUPPORTED, "Drive ejection is unavailable"
            )
        if not self._lock.acquire(blocking=False):
            raise DeviceError(DeviceErrorCode.BUSY, "This drive has an active session")
        try:
            self._backend.set_tray(
                self.info.identifier,
                cancel,
                opened=True,
                generation=self._snapshot.generation,
            )
        finally:
            self._lock.release()

    def with_declared_features(self, settings: SecureSettings) -> HardwareDrive:
        """Apply adapter guarantees as defaults, separate from measured results.

        Native adapters leave these unknown. A controlled source can guarantee
        addressed positions, its C2 format and native cache handling. Detection
        and explicit choices can override these defaults without erasing them.
        """
        declared = replace(self, declared_features=settings)
        return declared.with_read_features(None, settings)

    def with_layout(self, enriched: DiscLayout) -> HardwareDrive:
        """Retain discovered indices without replacing the loaded TOC or lifetime."""
        original_geometry = tuple(
            (
                track.number,
                track.start,
                track.end,
                track.kind,
                track.emphasis.toc,
                track.copy_permitted,
            )
            for track in self.layout.tracks
        )
        enriched_geometry = tuple(
            (
                track.number,
                track.start,
                track.end,
                track.kind,
                track.emphasis.toc,
                track.copy_permitted,
            )
            for track in enriched.tracks
        )
        if (
            enriched.media_id != self.layout.media_id
            or enriched.lead_out != self.layout.lead_out
            or enriched.sessions != self.layout.sessions
            or enriched_geometry != original_geometry
        ):
            raise ValueError("Discovered layout differs from the loaded TOC or media")

        return replace(self, layout=enriched)

    def with_cache_rule(self, rule: CacheRule | None) -> HardwareDrive:
        """Configure this loaded drive directly, retaining its identity and lock.

        The caller determines cache settings from drive detection. None leaves
        the native adapter's capabilities unchanged. Configuration does not
        itself detect cache behavior or grant C2 support.
        """
        return replace(
            self,
            info=configured_info(self._native_info, rule),
            _cache_rule=rule,
            secure_settings=None,
        )

    def with_read_features(
        self,
        rule: CacheRule | None,
        settings: SecureSettings,
        *,
        selectable_speeds: tuple[int, ...] | None = None,
    ) -> HardwareDrive:
        configured = self.with_cache_rule(rule)
        return replace(
            configured,
            info=replace(configured.info, supports_c2=settings.use_c2),
            secure_settings=settings,
            _selectable_speeds=selectable_speeds,
        )

    def with_audio_reading(self, reading: AudioReading) -> HardwareDrive:
        """Read this drive with a chosen command and sample layout."""
        if reading == self.audio_reading:
            return self
        return replace(self, audio_reading=reading)

    def with_cd_text(self, reads: bool) -> HardwareDrive:
        """Read CD-Text from this drive, or leave it unread."""
        if reads == self.reads_cd_text:
            return self
        return replace(self, reads_cd_text=reads)

    def open(
        self, media_id: str, *, cancel: CancellationToken | None = None
    ) -> AbstractContextManager[ReadSession]:
        return self._open(
            media_id,
            cancel,
            self.info,
            self._cache_rule,
            time.perf_counter,
            selectable_speeds=self._selectable_speeds,
        )

    def inspect(
        self,
        cancel: CancellationToken,
        *,
        clock: Callable[[], float] = time.perf_counter,
    ) -> AbstractContextManager[HardwareSession]:
        """Permit C2 command attempts without treating them as detected support."""
        # Exclude configured eviction assumptions, while retaining any freshness
        # guarantee actually supplied by the native adapter itself.
        info = replace(
            self._native_info,
            supports_c2=True,
            supports_cache_bypass=False,
            requires_cache_bypass=False,
        )
        return self._open(self.layout.media_id, cancel, info, None, clock)

    @contextmanager
    def _open(
        self,
        media_id: str,
        cancel: CancellationToken | None,
        info: DriveInfo,
        rule: CacheRule | None,
        clock: Callable[[], float],
        *,
        selectable_speeds: tuple[int, ...] | None = None,
    ) -> Generator[HardwareSession]:
        cancel = cancel if cancel is not None else CancellationToken()
        cancel.check()
        if media_id != self.layout.media_id:
            raise DeviceError(
                DeviceErrorCode.MEDIA_CHANGED, "Loaded media differs from the plan"
            )

        if not self._lock.acquire(blocking=False):
            raise DeviceError(
                DeviceErrorCode.BUSY, "This drive already has an active session"
            )

        connection: HardwareConnection | None = None
        session: HardwareSession | None = None

        def eject_owned(token: CancellationToken) -> None:
            nonlocal connection
            token.check()
            if not isinstance(self._backend, TrayBackend):
                raise DeviceError(
                    DeviceErrorCode.UNSUPPORTED, "Drive ejection is unavailable"
                )
            assert connection is not None and session is not None
            reader, connection = connection, None
            session.closed = True
            reader.close()
            # Keep the same per-device lock while macOS unmounts/ejects and
            # while other adapters open their short-lived control handle.
            self._backend.set_tray(
                self.info.identifier,
                token,
                opened=True,
                generation=self._snapshot.generation,
            )

        try:
            connection = self._backend.connect(self.info.identifier, cancel)
            if (
                connection.info != self._native_info
                or connection.identity(cancel) != self.identity
            ):
                raise DeviceError(
                    DeviceErrorCode.MEDIA_CHANGED, "Drive capabilities have changed"
                )

            session = HardwareSession(
                connection,
                self.layout,
                self._snapshot,
                info,
                rule,
                clock,
                eject=eject_owned,
                selectable_speeds=selectable_speeds,
                reading=self.audio_reading,
            )
            if self.audio_reading.method != DEFAULT_METHOD:
                session.use_read_method(self.audio_reading.method, cancel)
            session.check_media(cancel)
            yield session
        finally:
            if session is not None:
                session.closed = True

            try:
                if connection is not None:
                    connection.close()
            finally:
                self._lock.release()
