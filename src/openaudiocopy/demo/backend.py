"""An optical-drive simulator behind the production hardware session boundary."""

from collections import OrderedDict
from dataclasses import replace
from uuid import uuid4

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode
from openaudiocopy.core.layout.edges import edge_regions
from openaudiocopy.core.layout.subchannel import QPosition, decode_position
from openaudiocopy.core.models.disc import DriveInfo, TrackIndex, TrackKind
from openaudiocopy.core.models.drive_speed import (
    CD_RATE_KBPS,
    DriveSpeed,
    validate_rate,
)
from openaudiocopy.core.models.emphasis import DiscEmphasis
from openaudiocopy.core.models.recovery import SecureSettings
from openaudiocopy.core.models.units import (
    SampleFrameCount,
    SampleFramePosition,
    SectorAddress,
    SectorCount,
)
from openaudiocopy.devices.hardware.capabilities import HardwareIdentity
from openaudiocopy.devices.hardware.interfaces import (
    AudioTransfer,
    DeviceListing,
    MediaSnapshot,
)

from .anchor_fault import anchor_window_fault
from .audio import AlbumPcm
from .catalog import Album, Scenario
from .disc_format import full_toc, subchannel
from .disc_metadata import cd_text, identifier
from .timing import ReadTiming


class DemoBackend:
    def __init__(
        self,
        album: Album,
        scenario: Scenario = Scenario.CLEAN,
        *,
        fast: bool = False,
    ) -> None:
        self.album = album
        self.layout = album.layout
        if scenario in (Scenario.PRE_EMPHASIS, Scenario.EMPHASIS_UNAVAILABLE):
            self.layout = replace(
                self.layout,
                tracks=tuple(
                    replace(track, emphasis=DiscEmphasis(toc=track.number % 2 == 1))
                    for track in self.layout.tracks
                ),
            )
        if scenario in (
            Scenario.HTOA_NEGATIVE,
            Scenario.HTOA_PARTIAL,
            Scenario.HTOA_UNREADABLE,
        ):
            first = self.layout.tracks[0]
            first = replace(
                first,
                indices=(TrackIndex(0, SectorAddress(-150)),)
                + tuple(index for index in first.indices if index.number != 0),
            )
            self.layout = replace(self.layout, tracks=(first, *self.layout.tracks[1:]))
        self.subchannel_layout = self.layout
        if scenario == Scenario.EMPHASIS_CONFLICT:
            self.subchannel_layout = replace(
                self.layout,
                tracks=tuple(
                    replace(track, emphasis=DiscEmphasis(toc=True))
                    if track.number == 1
                    else track
                    for track in self.layout.tracks
                ),
            )
        self.scenario = scenario
        self.subchannel_reads: dict[int, int] = {}
        self.fast = fast
        cached = scenario in (Scenario.CACHED, Scenario.SLOW_C2, Scenario.SLOW_REGION)
        variant = "cached" if cached else "direct"
        if scenario == Scenario.SLOW_C2:
            variant = "slow-c2"
        if scenario.read_correction:
            variant = scenario.name.lower()
        self.info = DriveInfo(
            identifier=f"virtual:openaudiocopy:{variant}",
            name=f"Virtual CD drive · {album.title}",
            virtual=True,
            max_read_sectors=SectorCount(64),
            supports_c2=True,
            supports_cache_bypass=True,
            supports_fresh_reads=True,
            requires_cache_bypass=cached,
        )
        # These are guarantees of this simulator's addressed reads, C2 payloads
        # and explicit cache bypass, not results from running drive detection.
        self.read_features = SecureSettings(
            align_reads=False,
            bypass_cache=cached,
            use_c2=True,
        )
        self.hardware_identity = HardwareIdentity(
            device_id=self.info.identifier,
            model="OpenAudioCopy Virtual CD",
            firmware="1",
            transport="simulated",
            environment="portable virtual drive",
        )
        self.source = AlbumPcm(
            self.layout,
            hidden_audio=scenario
            in (
                Scenario.GAP_AUDIO,
                Scenario.HTOA_NEGATIVE,
                Scenario.HTOA_PARTIAL,
                Scenario.HTOA_UNREADABLE,
            ),
        )
        self.snapshot = MediaSnapshot(
            f"{album.key}:{scenario.name}:{uuid4()}", full_toc(self.layout)
        )
        self.removed = False
        self.disconnected = False
        self.tray_open = False
        self.tray_locks = 0
        self.tray_commands: list[str] = []
        self.recovery_reads: dict[int, int] = {}
        self.tray_error: DeviceErrorCode | None = None
        if scenario == Scenario.TRAY_BUSY:
            self.tray_error = DeviceErrorCode.BUSY
        elif scenario == Scenario.TRAY_UNSUPPORTED:
            self.tray_error = DeviceErrorCode.UNSUPPORTED
        self.cache: OrderedDict[int, bytes] = OrderedDict()
        self.speed_kbps = 24 * CD_RATE_KBPS
        self.speed_requests: list[int | None] = []
        self.timing = ReadTiming()
        speed_tracks = self.layout.tracks[:1]
        if scenario == Scenario.SPEED_RECURRING:
            speed_tracks = self.layout.tracks
        self.speed_faults = frozenset(
            track.start + 90
            for track in speed_tracks
            if track.kind == TrackKind.AUDIO and track.start + 90 < track.end
        )

    def discover(self, cancel: CancellationToken) -> tuple[DeviceListing, ...]:
        cancel.check()
        if self.disconnected:
            return ()
        return (DeviceListing(self.info, not self.removed),)

    def connect(self, identifier: str, cancel: CancellationToken) -> DemoConnection:
        cancel.check()
        if identifier != self.info.identifier or self.disconnected:
            raise DeviceError(
                DeviceErrorCode.DISCONNECTED, "Virtual drive disconnected"
            )
        return DemoConnection(self)

    def simulate_media_change(self, action: str) -> None:
        """User-operated virtual hardware events; reads still use normal sessions."""
        if action == "disconnect":
            self.disconnected = True
        elif action == "reconnect":
            self.disconnected = False
        elif action == "remove":
            self.removed = True
        elif action == "insert":
            self.removed = False
            self.tray_open = False
        else:
            raise ValueError("Unknown virtual drive action")
        self.snapshot = replace(self.snapshot, generation=str(uuid4()))
        self.cache.clear()
        self.recovery_reads.clear()
        self.timing = ReadTiming()

    def set_tray(
        self,
        identifier: str,
        cancel: CancellationToken,
        *,
        opened: bool,
        generation: str | None,
    ) -> None:
        connection = self.connect(identifier, cancel)
        try:
            if (
                generation is not None
                and connection.media(cancel).generation != generation
            ):
                raise DeviceError(
                    DeviceErrorCode.MEDIA_CHANGED, "Virtual CD was replaced"
                )
            if self.tray_error is not None:
                raise DeviceError(self.tray_error, "Virtual tray command failed")
            if self.tray_locks:
                raise DeviceError(DeviceErrorCode.BUSY, "Virtual tray is locked")
            self.tray_commands.append("eject" if opened else "close")
            self.simulate_media_change("remove" if opened else "insert")
            self.tray_open = opened
        finally:
            connection.close()


class DemoConnection:
    def __init__(self, backend: DemoBackend) -> None:
        self.backend = backend
        self.info = backend.info
        self.closed = False
        self.attempts: dict[int, int] = {}
        self.anchor_reads: dict[int, int] = {}
        self.reads = 0
        self._tray_locked = False

    def _check(self, cancel: CancellationToken) -> None:
        cancel.check()
        if self.closed:
            raise DeviceError(DeviceErrorCode.CLOSED, "Virtual connection is closed")
        if self.backend.disconnected:
            raise DeviceError(
                DeviceErrorCode.DISCONNECTED, "Virtual drive disconnected"
            )

    def identity(self, cancel: CancellationToken) -> HardwareIdentity:
        self._check(cancel)
        return self.backend.hardware_identity

    def media(self, cancel: CancellationToken) -> MediaSnapshot:
        self._check(cancel)
        if self.backend.removed:
            raise DeviceError(DeviceErrorCode.NO_MEDIA, "Virtual disc was removed")
        return self.backend.snapshot

    def media_generation(self, cancel: CancellationToken) -> str:
        return self.media(cancel).generation

    def set_tray_locked(self, locked: bool, cancel: CancellationToken) -> None:
        self._check(cancel)
        if locked and self.backend.tray_error is not None:
            raise DeviceError(self.backend.tray_error, "Virtual tray command failed")
        if locked != self._tray_locked:
            self.backend.tray_locks += 1 if locked else -1
            self.backend.tray_commands.append("lock" if locked else "unlock")
            self._tray_locked = locked

    def read_speed(self, cancel: CancellationToken) -> DriveSpeed:
        self.media(cancel)
        if self.backend.scenario == Scenario.SPEED_UNSUPPORTED:
            raise DeviceError(
                DeviceErrorCode.UNSUPPORTED, "Virtual drive has no speed control"
            )
        return DriveSpeed(self.backend.speed_kbps, 48 * CD_RATE_KBPS)

    def set_read_speed(self, kbps: int | None, cancel: CancellationToken) -> None:
        self.media(cancel)
        if kbps is not None:
            validate_rate(kbps)
        if self.backend.scenario == Scenario.SPEED_UNSUPPORTED:
            raise DeviceError(
                DeviceErrorCode.UNSUPPORTED, "Virtual drive has no speed control"
            )
        self.backend.speed_requests.append(kbps)
        if self.backend.scenario == Scenario.SPEED_IGNORED:
            return
        if kbps is None:
            self.backend.speed_kbps = 48 * CD_RATE_KBPS
            return
        if self.backend.scenario == Scenario.SPEED_ROUNDED:
            self.backend.speed_kbps = max(
                CD_RATE_KBPS * rate
                for rate in (1, 2, 4, 8, 16, 24, 32, 48)
                if CD_RATE_KBPS * rate <= max(CD_RATE_KBPS, kbps)
            )
        elif self.backend.scenario != Scenario.SPEED_IGNORED:
            self.backend.speed_kbps = min(48 * CD_RATE_KBPS, max(CD_RATE_KBPS, kbps))
        # Setting speed does not evict the simulated cache.

    def read_cd_text(self, cancel: CancellationToken) -> bytes:
        self.media(cancel)
        return cd_text(self.backend.album, self.backend.scenario)

    def read_catalog(self, cancel: CancellationToken) -> str | None:
        self.media(cancel)
        return identifier(self.backend.album, self.backend.scenario)

    def read_isrc(self, track_number: int, cancel: CancellationToken) -> str | None:
        self.media(cancel)
        return identifier(self.backend.album, self.backend.scenario, track_number)

    def read_audio(
        self,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
        *,
        bypass_cache: bool,
        c2: bool,
    ) -> AudioTransfer:
        return self._read_audio(
            start, count, cancel, bypass_cache=bypass_cache, c2=c2, edge=False
        )

    def read_edge_audio(
        self,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
        *,
        bypass_cache: bool,
        c2: bool,
    ) -> AudioTransfer:
        if self.backend.scenario not in (
            Scenario.LEAD_IN,
            Scenario.LEAD_OUT,
            Scenario.HTOA_NEGATIVE,
            Scenario.HTOA_PARTIAL,
            Scenario.HTOA_UNREADABLE,
        ):
            raise DeviceError(
                DeviceErrorCode.UNSUPPORTED, "Virtual drive cannot read this edge"
            )
        return self._read_audio(
            start, count, cancel, bypass_cache=bypass_cache, c2=c2, edge=True
        )

    def _read_audio(
        self,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
        *,
        bypass_cache: bool,
        c2: bool,
        edge: bool,
    ) -> AudioTransfer:
        self.media(cancel)
        self.reads += 1
        if self.backend.scenario == Scenario.MEDIA_CHANGE and self.reads >= 4:
            self.backend.removed = True
            self.media(cancel)
        layout = self.backend.layout
        regions = edge_regions(layout) if edge else layout.audio_regions()
        if count <= 0 or not any(
            first <= start and start + count <= last for first, last in regions
        ):
            raise DeviceError(DeviceErrorCode.OUT_OF_RANGE, "Outside virtual audio")

        if self.backend.scenario == Scenario.HTOA_UNREADABLE and start < 0:
            raise DeviceError(DeviceErrorCode.READ_FAILED, "Hidden audio is unreadable")

        cached = self.backend.scenario in (
            Scenario.CACHED,
            Scenario.SLOW_C2,
            Scenario.SLOW_REGION,
        )
        hit = (
            cached
            and not bypass_cache
            and any(
                sector in self.backend.cache for sector in range(start, start + count)
            )
        )
        fully_cached = hit and all(
            sector in self.backend.cache for sector in range(start, start + count)
        )
        self.backend.timing.wait(
            start,
            count,
            self.backend.speed_kbps,
            cancel,
            cached=fully_cached,
            fast=self.backend.fast,
        )
        if (
            c2
            and self.backend.scenario == Scenario.SLOW_C2
            and not self.backend.fast
            and not fully_cached
        ):
            # Model a slower command format, independently of PCM or C2 flags.
            cancel.wait(0.03 + count / (75 * 4))
        if self.backend.scenario == Scenario.SLOW_REGION and not fully_cached:
            slow_start = self.backend.layout.tracks[0].start + 90
            if start < slow_start + 64 and slow_start < start + count:
                # A successful command can still stall on difficult media.
                cancel.wait(0.001 if self.backend.fast else 0.25)
        self.media(cancel)
        source = None
        if not cached:
            fault = None
            if self.backend.scenario == Scenario.WRONG_ANCHOR:
                fault = anchor_window_fault(
                    self.anchor_reads, start, self.backend.layout.tracks[0].start
                )
            shift = fault.shift_frames if fault is not None else 0
            source = self.backend.source.read(
                SampleFramePosition(
                    start * 588 - self.backend.scenario.read_correction + shift
                ),
                SampleFrameCount(count * 588),
            )
            if fault is not None and fault.corrupt_frames:
                data = bytearray(source)
                for frame in fault.corrupt_frames:
                    offset = (frame - start * 588) * 4
                    if 0 <= offset < len(data):
                        data[offset] ^= 1
                source = bytes(data)
        blocks = []
        for sector in range(start, start + count):
            cancel.check()
            pointers = bytes(294)
            if cached and not bypass_cache and sector in self.backend.cache:
                pcm = self.backend.cache[sector]
            else:
                prepared = None
                if source is not None:
                    offset = (sector - start) * 2352
                    prepared = source[offset : offset + 2352]
                try:
                    pcm, pointers = self._sector(sector, prepared)
                except DeviceError as error:
                    if error.code == DeviceErrorCode.READ_FAILED:
                        self.backend.timing.read_error(cancel, fast=self.backend.fast)
                    raise
                if cached:
                    self.backend.cache[sector] = pcm
                    while len(self.backend.cache) > 16:
                        self.backend.cache.popitem(last=False)
            blocks.append(pcm + pointers if c2 else pcm)
        return AudioTransfer(b"".join(blocks), c2_pointers=c2, fresh=not hit)

    def _sector(self, sector: int, pcm: bytes | None = None) -> tuple[bytes, bytes]:
        if pcm is None:
            pcm = self.backend.source.read(
                SampleFramePosition(
                    sector * 588 - self.backend.scenario.read_correction
                ),
                SampleFrameCount(588),
            )
        scenario = self.backend.scenario
        if scenario == Scenario.BIT_RECOVERY:
            if sector == self.backend.layout.tracks[0].start + 20:
                attempt = self.attempts.get(sector, 0) + 1
                self.attempts[sector] = attempt
                # Every response is wrong at this word, but different bits
                # are damaged. Only the frozen independent reference can
                # authorize the synthesized candidate as recovered audio.
                data = bytearray(pcm)
                data[400] ^= 1 << ((attempt - 1) % 8)
                return bytes(data), bytes(294)
            return pcm, bytes(294)
        if scenario == Scenario.CORRELATED_ORDERING:
            if sector == self.backend.layout.tracks[0].start + 20:
                attempt = self.attempts.get(sector, 0) + 1
                self.attempts[sector] = attempt
                if attempt % 3 == 2:
                    return pcm, bytes(294)
                # A repeated omission and compensating repetition preserve the
                # packet length while changing word order inside the sector.
                data = bytearray(pcm)
                data[440:536] = data[442:536] + data[534:536]
                return bytes(data), bytes(294)
            return pcm, bytes(294)
        if scenario == Scenario.DENSE_CONFLICTS:
            if sector == self.backend.layout.tracks[0].start + 20:
                attempt = self.attempts.get(sector, 0) + 1
                self.attempts[sector] = attempt
                if attempt % 3 == 2:
                    return pcm, bytes(294)
                data = bytearray(pcm)
                # Three-word exact islands separate repeated substitutions.
                # All expected PCM and verification records stay independent.
                for word in range(101, 801, 4):
                    data[word * 2] ^= 0x55
                return bytes(data), bytes(294)
            return pcm, bytes(294)
        if scenario in (Scenario.CORRELATED_REPAIR, Scenario.MIXED_CONFLICTS_REPAIR):
            distance = sector - self.backend.layout.tracks[0].start
            if scenario == Scenario.MIXED_CONFLICTS_REPAIR and distance in (20, 30):
                attempt = self.attempts.get(sector, 0) + 1
                self.attempts[sector] = attempt
                if attempt % 3 != 2:
                    return pcm, bytes(294)
                data = bytearray(pcm)
                data[200:296] = data[202:296] + data[294:296]
                return bytes(data), bytes(294)
            first_error = 100 if scenario == Scenario.MIXED_CONFLICTS_REPAIR else 20
            if first_error <= distance <= first_error + 80 and distance % 10 == 0:
                attempt = self.attempts.get(sector, 0) + 1
                self.attempts[sector] = attempt
                # Nine errors occupy one CTDB word column. Only two locations
                # disagree between reads; the remaining seven are unanimous.
                # Expected service responses remain the frozen clean album.
                if distance <= first_error + 10 and attempt % 3 == 2:
                    return pcm, bytes(294)
                data = bytearray(pcm)
                data[400] ^= 0x55
                return bytes(data), bytes(294)
            return pcm, bytes(294)
        if scenario == Scenario.DENSE_ERRORS:
            first = self.backend.layout.tracks[0].start
            if first + 16 <= sector < first + 48:
                attempt = self.attempts.get(sector, 0) + 1
                self.attempts[sector] = attempt
                # Different acquisitions damage different original words. No
                # individual packet is intact, but the clean samples agree.
                data = bytearray(pcm)
                word = 100 + (attempt % 4) * 3
                data[word * 2] ^= 0x55
                return bytes(data), bytes(294)
            return pcm, bytes(294)
        if scenario in (
            Scenario.SPEED_RECOVERY,
            Scenario.SPEED_RECURRING,
            Scenario.SPEED_ROUNDED,
        ):
            if (
                sector in self.backend.speed_faults
                and self.backend.speed_kbps > 8 * CD_RATE_KBPS
            ):
                raise DeviceError(
                    DeviceErrorCode.READ_FAILED, "Virtual read failed at this speed"
                )
            return pcm, bytes(294)

        first = self.backend.layout.tracks[0]
        target = first.start + 90
        if scenario in (Scenario.GAP_RECOVERABLE, Scenario.GAP_UNREADABLE):
            target = first.pregap_start + 90
        if sector != target:
            return pcm, bytes(294)
        self.attempts[sector] = self.attempts.get(sector, 0) + 1
        if scenario in (
            Scenario.RETRY_REQUIRED,
            Scenario.REVISIT,
            Scenario.DATABASE_CONFIRM,
            Scenario.DATABASE_REPAIR,
        ):
            attempt = self.backend.recovery_reads.get(sector, 0) + 1
            self.backend.recovery_reads[sector] = attempt
            damaged_reads = 24 if scenario == Scenario.REVISIT else 32
            changed = scenario == Scenario.DATABASE_REPAIR or (
                scenario in (Scenario.RETRY_REQUIRED, Scenario.REVISIT)
                and attempt <= damaged_reads
                and attempt % 2
            )
            data = bytearray(pcm)
            if changed:
                data[400] ^= 0x55
            flags = bytearray(294)
            if scenario in (Scenario.DATABASE_CONFIRM, Scenario.DATABASE_REPAIR) or (
                scenario in (Scenario.RETRY_REQUIRED, Scenario.REVISIT)
                and attempt <= damaged_reads
            ):
                flags[400 // 8] = 0x80 >> (400 % 8)
            return bytes(data), bytes(flags)
        if scenario in (Scenario.UNREADABLE, Scenario.GAP_UNREADABLE):
            raise DeviceError(DeviceErrorCode.READ_FAILED, "Unreadable virtual sector")
        corrupt = (
            scenario == Scenario.DAMAGED
            or (
                scenario in (Scenario.RECOVERABLE, Scenario.GAP_RECOVERABLE)
                and self.attempts[sector] == 1
            )
            or (scenario == Scenario.REPEATED_ERRORS and self.attempts[sector] <= 2)
            or (
                scenario == Scenario.CORRELATED_ERRORS
                and self.attempts[sector] % 3 != 2
            )
        )
        if not corrupt:
            return pcm, bytes(294)

        data = bytearray(pcm)
        data[400] ^= 0x55
        flags = bytearray(294)
        if scenario in (Scenario.RECOVERABLE, Scenario.GAP_RECOVERABLE):
            flags[400 // 8] = 0x80 >> (400 % 8)
        return bytes(data), bytes(flags)

    def read_subchannel(
        self,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
    ) -> bytes:
        self.media(cancel)
        if self.backend.scenario == Scenario.EMPHASIS_UNAVAILABLE:
            raise DeviceError(DeviceErrorCode.UNSUPPORTED, "Subchannel unavailable")
        if self.backend.scenario == Scenario.HTOA_PARTIAL and start < -75:
            raise DeviceError(
                DeviceErrorCode.UNSUPPORTED, "Earlier subchannel is unavailable"
            )
        result = bytearray()
        try:
            for sector in range(start, start + count):
                cancel.check()
                packet = subchannel(self.backend.subchannel_layout, sector)
                if self.backend.scenario == Scenario.GAP_Q_ERRORS:
                    visits = self.backend.subchannel_reads.get(sector, 0) + 1
                    self.backend.subchannel_reads[sector] = visits
                    tracks = self.backend.subchannel_layout.tracks
                    if len(tracks) >= 2 and sector == tracks[1].pregap_start - 1:
                        changed = bytearray(packet)
                        changed[79] ^= 0x40  # Q absolute-frame bit; CRC unchanged.
                        packet = bytes(changed)
                    elif (
                        len(tracks) >= 3
                        and sector == tracks[-1].pregap_start - 2
                        and visits == 1
                    ):
                        packet = subchannel(self.backend.subchannel_layout, sector - 8)
                result.extend(packet)
        except ValueError as error:
            raise DeviceError(DeviceErrorCode.OUT_OF_RANGE, str(error)) from error
        return bytes(result)

    def close(self) -> None:
        if self._tray_locked:
            self.backend.tray_locks -= 1
            self.backend.tray_commands.append("unlock-on-close")
            self._tray_locked = False
        self.closed = True

    def position_samples(
        self,
        start: SectorAddress,
        end: SectorAddress,
        cancel: CancellationToken,
        *,
        play: bool,
    ) -> tuple[QPosition, ...]:
        self.media(cancel)
        if self.backend.scenario == Scenario.EMPHASIS_UNAVAILABLE:
            raise DeviceError(
                DeviceErrorCode.UNSUPPORTED, "Position reports unavailable"
            )
        positions = []
        for address in range(start, end if play else start + 1):
            cancel.check()
            position = decode_position(
                subchannel(self.backend.subchannel_layout, address)
            )
            if position is not None:
                positions.append(position)
        return tuple(positions)
