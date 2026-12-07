"""An optical-drive simulator behind the production hardware session boundary."""

from collections import OrderedDict
from dataclasses import replace
from uuid import uuid4

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode
from openaudiocopy.core.layout.subchannel import QPosition, decode_position
from openaudiocopy.core.models.disc import (
    DiscTrack,
    DriveInfo,
    TrackIndex,
    TrackKind,
)
from openaudiocopy.core.models.drive_speed import (
    CD_RATE_KBPS,
    DriveSpeed,
    validate_rate,
)
from openaudiocopy.core.models.emphasis import DiscEmphasis
from openaudiocopy.core.models.read_command import DEFAULT_METHOD, ReadMethod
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

from .audio import AlbumPcm
from .catalog import Album, Scenario
from .disc_format import (
    catalog_subchannel,
    frames_without_position,
    full_toc,
    subchannel,
)
from .disc_metadata import cd_text, identifier
from .drive_reads import drive_reach, with_whole_first_pregap
from .mixed_mode import (
    audio_coded_regions,
    data_pregap_sectors,
    with_data_after_audio,
)
from .offset_test import OffsetTestPcm
from .sector_damage import (
    LOST_POSITION_FRAMES,
    NO_C2_POINTERS,
    SKIPPED_TURN_FRAMES,
    Concealment,
    conceal,
    concealed_sectors,
    damaged_sectors,
    lost_position_sector,
    read_damaged_sector,
    scratch_pointers,
    scratched_sector,
    skips_turn,
)
from .stream_position import start_shift_frames
from .timing import ReadTiming

# Subchannel sectors the simulated drive buffers in the stale-position condition.
STALE_BUFFER_SECTORS = 400


# The rates the virtual drive can be set to. Other scenarios round another
# way or ignore requests.
SELECTABLE_KBPS = tuple(
    CD_RATE_KBPS * multiple for multiple in (1, 2, 4, 6, 8, 12, 16, 24, 32, 40, 48)
)


# Discs the virtual drive can hold instead of its album, with what a real
# drive's answers make OAC say about them.
NOT_AUDIO = {
    "blank": "The CD in the drive is blank.",
    "dvd": "The drive holds a DVD, not an audio CD.",
}

# Drives whose read commands differ from the ordinary virtual drive's. Their
# own model keeps a read command chosen for one from reaching the others.
DRIVE_MODELS = {
    Scenario.DENSITY_ONLY: "OpenAudioCopy Virtual CD · older",
    Scenario.LEAD_OUT_D8: "OpenAudioCopy Virtual CD · vendor commands",
}


def _refused(method: ReadMethod) -> DeviceError:
    return DeviceError(
        DeviceErrorCode.UNSUPPORTED,
        f"The virtual drive refuses Read command {method.label}",
    )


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
        if scenario == Scenario.DATA_PREGAP_UNREADABLE:
            self.layout = with_data_after_audio(self.layout)
        # The subchannel as recorded, with the first pregap from sector -150,
        # whatever part of it the drive can reach.
        self.subchannel_layout = with_whole_first_pregap(self.layout)
        if scenario == Scenario.EMPHASIS_CONFLICT:
            self.subchannel_layout = replace(
                self.subchannel_layout,
                tracks=tuple(
                    replace(track, emphasis=DiscEmphasis(toc=True))
                    if track.number == 1
                    else track
                    for track in self.subchannel_layout.tracks
                ),
            )
        self.scenario = scenario
        self.reach = drive_reach(scenario)
        # Every read command a connection was asked to use, accepted or not.
        self.method_requests: list[ReadMethod] = []
        self.subchannel_reads: dict[int, int] = {}
        self.stale_displacement: dict[int, int] = {}
        self.fast = fast
        cached = scenario in (Scenario.CACHED, Scenario.SLOW_REGION)
        variant = "cached" if cached else "direct"
        if scenario.read_correction:
            variant = scenario.name.lower()
        accurate_stream = scenario != Scenario.NO_ACCURATE_STREAM
        if not accurate_stream:
            variant = "no-accurate-stream"
        if scenario in DRIVE_MODELS:
            variant = scenario.name.lower().replace("_", "-")
        # Only READ CD returns C2 error pointers.
        c2 = any(method.read_cd for method in self.reach.methods)
        self.info = DriveInfo(
            identifier=f"virtual:openaudiocopy:{variant}",
            name=f"Virtual CD drive · {album.title}",
            virtual=True,
            max_read_sectors=SectorCount(64),
            supports_c2=c2,
            supports_cache_bypass=True,
            supports_fresh_reads=True,
            requires_cache_bypass=cached,
        )
        # These are guarantees of this simulator's addressed reads, C2 payloads
        # and explicit cache bypass, not results from running drive detection.
        # C2 information is not used together with aligned reads.
        self.read_features = SecureSettings(
            align_reads=not accurate_stream,
            bypass_cache=cached,
            use_c2=accurate_stream and c2,
        )
        self.hardware_identity = HardwareIdentity(
            model=DRIVE_MODELS.get(scenario, "OpenAudioCopy Virtual CD"),
            firmware="1",
            transport="simulated",
            connection="virtual",
        )
        self.source: AlbumPcm | OffsetTestPcm = AlbumPcm(
            self.layout,
            hidden_audio=scenario
            in (
                Scenario.GAP_AUDIO,
                Scenario.HTOA_NEGATIVE,
                Scenario.HTOA_PARTIAL,
                Scenario.HTOA_UNREADABLE,
            ),
        )
        if album.offset_test_shift is not None:
            self.source = OffsetTestPcm(album.offset_test_shift)
        self.snapshot = MediaSnapshot(
            f"{album.key}:{scenario.name}:{uuid4()}", full_toc(self.layout)
        )
        self.removed = False
        # A disc without a CD table of contents, as a real drive reports it:
        # why there is no audio CD, or None for the album.
        self.not_audio: str | None = None
        self.disconnected = False
        self.tray_open = False
        self.tray_locks = 0
        self.tray_commands: list[str] = []
        self.tray_error: DeviceErrorCode | None = None
        if scenario == Scenario.TRAY_BUSY:
            self.tray_error = DeviceErrorCode.BUSY
        elif scenario == Scenario.TRAY_UNSUPPORTED:
            self.tray_error = DeviceErrorCode.UNSUPPORTED
        self.cache: OrderedDict[int, bytes] = OrderedDict()
        self.speed_kbps = 24 * CD_RATE_KBPS
        self.speed_requests: list[int | None] = []
        self.timing = ReadTiming()
        self.damaged_sectors = damaged_sectors(scenario, self.layout)

        # Sectors that cannot be read above 8x in the speed scenarios.
        speed_tracks: tuple[DiscTrack, ...] = ()
        if scenario in (Scenario.SPEED_RECOVERY, Scenario.SPEED_ROUNDED):
            speed_tracks = self.layout.tracks[:1]
        elif scenario == Scenario.SPEED_RECURRING:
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
            self.not_audio = None
            self.tray_open = False
        elif action in NOT_AUDIO:
            self.removed = False
            self.not_audio = NOT_AUDIO[action]
            self.tray_open = False
        else:
            raise ValueError("Unknown virtual drive action")
        self.snapshot = replace(self.snapshot, generation=str(uuid4()))
        self.cache.clear()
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
        # How often this connection has read each damaged sector.
        self.attempts: dict[int, int] = {}
        self.concealment = Concealment(
            concealed_sectors(backend.scenario, backend.layout)
        )
        self.reads = 0
        self.read_method = DEFAULT_METHOD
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
        if self.backend.not_audio is not None:
            raise DeviceError(DeviceErrorCode.NOT_AUDIO, self.backend.not_audio)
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
        else:
            # A request is a minimum: the drive takes its next rate at or above.
            self.backend.speed_kbps = next(
                (rate for rate in SELECTABLE_KBPS if rate >= kbps),
                SELECTABLE_KBPS[-1],
            )
        # Setting speed does not evict the simulated cache.

    def use_read_method(self, method: ReadMethod, cancel: CancellationToken) -> None:
        self._check(cancel)
        self.backend.method_requests.append(method)
        if method not in self.backend.reach.methods:
            raise _refused(method)
        self.read_method = method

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
        self._check_method(c2=c2)
        self.reads += 1
        if self.backend.scenario == Scenario.MEDIA_CHANGE and self.reads >= 4:
            self.backend.removed = True
            self.media(cancel)
        layout = self.backend.layout
        regions = audio_coded_regions(layout)
        if edge:
            regions = self.backend.reach.readable_regions(
                regions, layout, self.read_method
            )
        if count <= 0 or not any(
            first <= start and start + count <= last for first, last in regions
        ):
            raise DeviceError(DeviceErrorCode.OUT_OF_RANGE, "Outside virtual audio")

        if self.backend.scenario == Scenario.HTOA_UNREADABLE and start < 0:
            raise DeviceError(DeviceErrorCode.READ_FAILED, "Hidden audio is unreadable")

        cached = self.backend.scenario in (Scenario.CACHED, Scenario.SLOW_REGION)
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
        if self.backend.scenario == Scenario.SLOW_REGION and not fully_cached:
            slow_start = self.backend.layout.tracks[0].start + 90
            if start < slow_start + 64 and slow_start < start + count:
                # A successful command can still stall on difficult media.
                cancel.wait(0.001 if self.backend.fast else 0.25)
        self.media(cancel)
        source = None
        skipped_from = None
        if not cached:
            shift = 0
            if (
                self.backend.scenario == Scenario.LOST_POSITION
                and start <= lost_position_sector(layout) < start + count
            ):
                # The whole transfer is displaced, as after a seek that settled
                # on the wrong place. Its sectors still agree with each other.
                shift = LOST_POSITION_FRAMES
            elif self.backend.scenario == Scenario.NO_ACCURATE_STREAM:
                shift = start_shift_frames(self.reads)
            source = self.backend.source.read(
                SampleFramePosition(
                    start * 588 - self.backend.scenario.read_correction + shift
                ),
                SampleFrameCount(count * 588),
            )
            if self._skips_turn(start, count):
                # The pickup lands on the preceding turn at the scratch and
                # reads on from there.
                skipped_from = scratched_sector(layout)
                source = source[: (skipped_from - start) * 2352] + (
                    self.backend.source.read(
                        SampleFramePosition(
                            skipped_from * 588
                            - self.backend.scenario.read_correction
                            - SKIPPED_TURN_FRAMES
                        ),
                        SampleFrameCount((start + count - skipped_from) * 588),
                    )
                )

        concealing = self.concealment.visit(start, count)
        blocks = []
        for sector in range(start, start + count):
            cancel.check()
            pointers = NO_C2_POINTERS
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
                if sector == skipped_from:
                    pointers = scratch_pointers()
                if concealing is not None and sector in self.concealment.sectors:
                    pcm, pointers = conceal(pcm, concealing)
                if cached:
                    self.backend.cache[sector] = pcm
                    while len(self.backend.cache) > 16:
                        self.backend.cache.popitem(last=False)
            blocks.append(pcm + pointers if c2 else pcm)
        return AudioTransfer(b"".join(blocks), c2_pointers=c2, fresh=not hit)

    def _check_method(self, *, c2: bool) -> None:
        """Refuse a read the drive does not understand, as a drive's sense says."""
        method = self.read_method
        if method not in self.backend.reach.methods:
            raise _refused(method)
        if c2 and not method.read_cd:
            raise DeviceError(
                DeviceErrorCode.UNSUPPORTED,
                f"Read command {method.label} cannot return C2 error pointers",
            )

    def _skips_turn(self, start: SectorAddress, count: SectorCount) -> bool:
        if self.backend.scenario != Scenario.SKIPPED_TURN:
            return False

        scratch = scratched_sector(self.backend.layout)
        if not start <= scratch < start + count:
            return False

        attempt = self.attempts.get(scratch, 0) + 1
        self.attempts[scratch] = attempt
        return skips_turn(attempt)

    def _sector(self, sector: int, pcm: bytes | None = None) -> tuple[bytes, bytes]:
        if pcm is None:
            pcm = self.backend.source.read(
                SampleFramePosition(
                    sector * 588 - self.backend.scenario.read_correction
                ),
                SampleFrameCount(588),
            )

        too_fast = self.backend.speed_kbps > 8 * CD_RATE_KBPS
        if sector in self.backend.speed_faults and too_fast:
            raise DeviceError(
                DeviceErrorCode.READ_FAILED, "Virtual read failed at this speed"
            )

        if sector not in self.backend.damaged_sectors:
            return pcm, NO_C2_POINTERS

        attempt = self.attempts.get(sector, 0) + 1
        self.attempts[sector] = attempt
        return read_damaged_sector(self.backend.scenario, pcm, attempt)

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
        self._check_reach(start)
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
                    elif len(tracks) >= 3 and self._answered_from_buffer(
                        sector, tracks[-1].pregap_start - 2
                    ):
                        packet = subchannel(self.backend.subchannel_layout, sector - 8)
                    elif len(tracks) >= 4 and self._answered_from_buffer(
                        sector, tracks[3].pregap_start
                    ):
                        changed = bytearray(packet)
                        changed[95] ^= 0x40  # Last bit of the Q checksum.
                        packet = bytes(changed)
                elif (
                    self.backend.scenario == Scenario.GAP_NO_POSITION
                    and sector
                    in frames_without_position(self.backend.subchannel_layout)
                ):
                    packet = catalog_subchannel(sector)
                elif self._position_unreadable(sector):
                    # The drive delivers no subchannel for these sectors.
                    packet = bytes(len(packet))
                result.extend(packet)
        except ValueError as error:
            raise DeviceError(DeviceErrorCode.OUT_OF_RANGE, str(error)) from error
        return bytes(result)

    def _check_reach(self, start: SectorAddress) -> None:
        """Refuse positions before the earliest sector the drive reads."""
        earliest = self.backend.reach.first_sector
        if start < earliest:
            raise DeviceError(
                DeviceErrorCode.OUT_OF_RANGE,
                f"The drive cannot read before sector {earliest}",
            )

    def _answered_from_buffer(self, sector: int, faulty: int) -> bool:
        """Whether one sector's first, faulty Q is still what the drive returns.

        A drive that settled in the wrong place after a seek, or read a frame
        badly, answers repeats of the request from its buffer. Only reading
        other sectors, more than the buffer holds, makes it read the place
        again. Each faulty sector counts those from its own first read.
        """
        if not self.backend.subchannel_reads.get(faulty):
            return False
        if sector != faulty:
            if abs(sector - faulty) > STALE_BUFFER_SECTORS:
                displaced = self.backend.stale_displacement
                displaced[faulty] = displaced.get(faulty, 0) + 1
            return False
        return self.backend.stale_displacement.get(faulty, 0) < STALE_BUFFER_SECTORS

    def _reported_sector(self, sector: int) -> int:
        """The sector whose position the drive reports while it is on this one.

        A current-position report comes from a position frame. On a sector
        that holds a catalog frame the drive repeats the last one it read.
        """
        if self.backend.scenario != Scenario.GAP_NO_POSITION:
            return sector

        without_position = frames_without_position(self.backend.subchannel_layout)
        while sector in without_position:
            sector -= 1
        return sector

    def _position_unreadable(self, sector: int) -> bool:
        """Whether the drive cannot report where it is on this sector."""
        if self.backend.scenario != Scenario.DATA_PREGAP_UNREADABLE:
            return False
        return sector in data_pregap_sectors(self.backend.subchannel_layout)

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
        if self.backend.scenario in (
            Scenario.EMPHASIS_UNAVAILABLE,
            Scenario.DATA_PREGAP_UNREADABLE,
        ):
            raise DeviceError(
                DeviceErrorCode.UNSUPPORTED, "Position reports unavailable"
            )
        self._check_reach(start)
        positions = []
        for address in range(start, end if play else start + 1):
            cancel.check()
            position = decode_position(
                subchannel(
                    self.backend.subchannel_layout, self._reported_sector(address)
                )
            )
            if position is not None:
                positions.append(position)
        return tuple(positions)
